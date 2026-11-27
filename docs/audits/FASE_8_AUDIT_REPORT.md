# Laporan Audit Arsitektur Forensik — FASE 8: Application Layer III (Market Intelligence, Stage 1/2 Analysis, Dialectical Debate, Quantitative Strategies, Memory & Backtest/Benchmark/Evals)

> **Dokumen**: `docs/audits/FASE_8_AUDIT_REPORT.md`
> **Tanggal Audit**: 2026-11-21
> **Peran Pengaudit**: Hostile Principal Quantitative Strategist, AI Reasoning Auditor & Backtest Integrity Architect
> **Cakupan Terverifikasi 100%**: **315 File Python** (**88.435 LOC** — dipindai AST 100% dan dibaca langsung 100% baris demi baris termasuk seluruh 14 God Files `>= 800 LOC`, 0% sampling) + **83 File Non-Python** (**3,98 MB**: `1` katalog strategi JSON, `65` fixture benchmark, `11` artefak hasil benchmark yang bocor ke `src/`, dan `6` fixture eval) + **Audit Silang** terhadap `domain/macro/regime_classifier.py`, `domain/indicators/regime_detector.py`, `domain/risk/portfolio_optimizer.py`, `domain/risk/correlation_matrix.py`, `domain/market/dynamic_correlation.py`, `application/graph/nodes/debate/*`, `application/scheduler/edge_strategy_runner.py`, `application/scheduler/playbook_curator.py`, `core/config/strategy_profiles.py`, `core/config/risk_defaults.py`, `config/settings.example.yaml`, `.importlinter`, `PRD.md`, `docs/designs/hybrid_profitability_architecture.md`, `docs/designs/ai_analysis_accuracy_pipeline.md`, serta **452 file unit test terkait Fase 8** (**2.918 fungsi test**).
> **Catatan Delta Cakupan vs `.audit_10_fase.md`**: Target historis `.audit_10_fase.md` mencatat `314` file `.py` + `81` non-`.py`. Audit live memverifikasi **315 file `.py` (+1)** karena `memory_compressor.py` dipindahkan ke `analysis/memory/` pada remediasi Fase 5 (menjadi `33` file vs `32`), serta **83 file non-`.py` (+2)** mencakup `analysis/strategies/catalog/synthesized_strategies.json` (`1`) dan `benchmark/{fixtures,results}` (`76` file) + `evals/fixtures` (`6` file). Seluruh **398 file (315 `.py` + 83 non-`.py`)** tercakup 100,00% tanpa sisa.
> **Prinsip Audit**: Zero-Trust Forensic Mindset (Hukum Besi 1–8 `.prompt_audit_10_fase.md`). Tidak satu pun file kode produksi di `src/` atau `tests/` diubah selama sesi audit ini.

---

## 1. Ringkasan Eksekutif & Skor Kesehatan Arsitektur Fase 8

### 1.1 Diagnosis Jujur untuk Pemilik (Bahasa Awam)

Fase 8 adalah **pusat riset kuantitatif, mesin analisis pasar Stage 1/2, ruang debat AI, sistem pembelajaran memori jangka panjang, sekaligus "timbangan kejujuran" (backtest, benchmark, & evals)** yang menentukan apakah strategi Monika benar-benar menghasilkan profit atau hanya ilusi angka.

Berdasarkan pemeriksaan forensik 100% baris demi baris terhadap seluruh 315 file Python (88.435 baris kode) dan 83 file data/fixture/hasil, **lapisan inteligensi, strategi kuantitatif, memori, dan pengujian backtest Monika saat ini berada dalam kondisi KRITIS — TIDAK DAPAT DIPERCAYA untuk memvalidasi strategi maupun mengelola modal live**. Temuan paling berbahaya bukan sekadar kode berantakan, melainkan **distorsi angka profitabilitas 4x–16x, kebocoran data masa depan (*look-ahead bias*), celah eksekusi strategi belum teruji dengan uang nyata, keracunan memori AI permanen, dan fabrikasi data makro palsu**:

1. **"Timbangan Backtest" Rusak Parah — Angka Profit & Sharpe Menipu Pemilik (`outcome_evaluator.py`, `report_generator.py`, `walk_forward_engine.py`, `isolated_strategy_harness.py`)**:
   - **Salah Satuan 4x–10x (`pnl_pct` Notional vs Ekuitas)**: `OutcomeEvaluator` (`outcome_evaluator.py:756-758`) menghitung `pnl_pct` sebagai persentase dari **nilai kontrak (notional)**, sedangkan `ReportGenerator` (`report_generator.py:69`), `AlphaValidation` (`alpha_validation.py:175`), dan `WalkForwardEngine` (`walk_forward_engine.py:203,244,320`) memperlakukan angka `pnl_pct` yang sama sebagai persentase dari **saldo akun (equity)**. Pada perdagangan FX/Gold ber-leverage, hasil uji tekanan biaya 2x (*cost-stress*), return tahunan WFO, dan Deflated Sharpe Ratio meleset **4x hingga 10x**!
   - **Inflasi Sharpe Ratio ~16x (`report_generator.py:122,267-272`)**: Jika tanggal mulai/akhir tidak diisi, `_resample_daily_returns` kembali ke return **per-transaksi**, lalu dikalikan $\sqrt{252}$ hingga $\sqrt{365}$ seolah-olah return harian.
   - **Kebocoran Masa Depan (*Look-Ahead Bias*) & *Fail-Open***: Di `IsolatedStrategyBacktestHarness` (`isolated_strategy_harness.py:597-602`), parser filter waktu SQL memakai `except Exception: pass` yang **membocorkan 100% bar masa depan** saat gagal parse, dan bar H4/D1 memakai `<= slice_cutoff` yang membocorkan *bar* yang belum tutup! Parahnya lagi, `IsolatedStrategyBacktestHarness` mempromosikan strategi **tanpa `RiskGate`, tanpa `PositionSizer`, tanpa komisi, tanpa swap, dan tanpa trailing stop** (`1R = 1%` float sintetis). Di `PointInTimeBacktestEngine:76-81`, bila inisialisasi `RiskGate` gagal, mesin diam-diam mengatur `self.gate = None` (*fail-open*) dan tetap menjalankan simulasi tanpa pengaman risiko!
   - **Simulasi Palsu di CLI (`batch_scenario_runner.py:54-106`)**: Modul yang dihubungkan ke CLI `simulation.py` ini mengabaikan `eval_fn_path`, `RiskGate`, dan `PositionSizer`, lalu sekadar menjumlahkan `price_delta` mentah!

2. **Strategi Kuantitatif Belum Teruji Bisa Tereksekusi Live, `DecayMonitor` *Fail-Open*, & `PretradeGate` Di-Bypass (`edge_strategy_runner.py`, `decay_monitor.py`, `pretrade_gate.py`, `strategies/*`)**:
   - **`EXPERIMENTAL` Lolos ke Live (`edge_strategy_runner.py:442-454`)**: Kontrak `StrategyTier.EXPERIMENTAL` (`base_strategy.py:16`) melarang keras eksekusi uang nyata. Namun `EdgeStrategyRunner` hanya memblokir `QUARANTINED` dan `alpha_*` yang belum inkubasi — strategi built-in belum tervalidasi (termasuk `london_gold_breakout` yang aktif di profil `hybrid_optimal` tanpa entri `EvidenceStore`!) tetap dieksekusi!
   - **`DecayMonitor` *Fail-Open* (`decay_monitor.py:171-173`)**: Jika strategi belum tercatat di `_health_map`, `is_tradeable()` langsung mengembalikan `True` — melanggar aturan keselamatan mutlak §1 `AGENTS.md`.
   - **`PretradeGate` Blanket Bypass (`pretrade_gate.py:129-130`)**: Keempat strategi aktif utama (`connors_rsi2_equity`, `asia_brk_metals`, `metals_donchian_trend`, `london_gold_breakout`) langsung dikembalikan `return True` di awal fungsi sehingga **100% melewati filter Volatility Chop, Volume Profile, ADX, dan Microstructure Anti-Chase**.
   - **Look-Ahead Bias di 6 Built-in + Seluruh 21 Strategi Sintetis (`synthesized/alpha_*.py`)**: Seluruh 21 file `alpha_*.py` tidak memiliki parameter `as_of`, 4 built-in melakukan query SQL mentah `PriceOHLCV.timestamp <= now` (membaca bar belum tutup), `alpha_xbrusd_e55dbf.py:80-81` memakai rolling pivot `center=True` (mengintip masa depan), dan `alpha_usdjpy_7c9264.py:59-60,105` memiliki syarat breakout yang mustahil secara matematis (`close > rolling_max(high)` tanpa `.shift(1)`).

3. **AI Diberi Data Makro Palsu, Prompt Berita Tembus *Prompt Injection*, & Skema Input Memalsukan Data Sendiri (`universal_macro_analyzer.py`, `news_digest/*`, `schemas/*`, `validators/*`)**:
   - **Data Makro Fiktif Saat DB Kosong (`universal_macro_analyzer.py:202-207,262,283-289,393`)**: Saat database makro kosong, kalkulator secara diam-diam mengembalikan angka NFP palsu (`185k`, `U-3: 4.1%`), rantai inflasi hardcoded (`ISM 53.2 -> PPI 0.2%`), suku bunga G10 usang (`USD 5.375%`), dan memetakan Emas (`XAUUSD`) ke `USD`!
   - **Kerentanan *Prompt Injection* pada Pipeline Berita (`news_digest/classification.py:417,610`, `verification.py:112,191,287`)**: Judul dan ringkasan berita yang di-scrape dari internet disuntikkan mentah-mentah ke prompt LLM tanpa sanitasi maupun escape tag `</untrusted_news_data>`, memungkinkan headline berbahaya membajak klasifikasi dampak berita.
   - **Auto-Fabrikasi Skema & Celah Validasi Geometri (`analysis_schemas.py:357-523`, `brief_schemas.py:203-307`, `precommit_gate.py:58,96,115`, `signal_arbitrator.py:249-266`)**: `SubmitFundamentalBriefSchema` otomatis mengarang `confidence=0.75`, `priced_in_score=5`, dan `strongest_counter_thesis` palsu saat LLM lupa mengisinya; `SubmitAssetAnalysisSchema` tidak pernah memeriksa `SL < Entry < TP`; `TradePreCommitGate` melewatkan seluruh cek geometri dan kesegaran harga saat `entry == 0.0`; dan `SignalArbitrator` melewatkan cek geometri saat `entry <= 0` dan `sl <= 0` bersamaan!
   - **Shadow Verifier Stage 1 Buta (`fundamental_stage.py:480-483,1208,1286`) & Mutasi Data Stage 2 (`specialist_pipeline.py:899,939`)**: Di mode agentic default, shadow verifier menerima string kosong `""`, sedangkan `SpecialistPipeline` melakukan shallow-copy yang merusak `raw_bundle_data["get_price_history_H4"]["bars"]` in-place dari `list` menjadi `dict`.

4. **Keracunan Memori Permanen (*Persistent Memory Poisoning*), SQL Injection, & Siklus Pembelajaran Putus (`memory/*`, `recursive_harness/*`)**:
   - **Keracunan Skill Permanen (`skills_guard.py:336-370`, `skill_crystallizer.py:217-265`, `recursive_harness/proposer.py:74`)**: Meskipun `SkillsGuard` memindai `.md` dengan `PromptInjectionScanner` (`score >= 0.70`), mekanisme auditnya **fail-open** (`except Exception: pass` di `:336-337,368-369`), **tidak memanggil `PlaybookLinter`** untuk memblokir instruksi override keselamatan trading di bawah ambang jailbreak 0,70 (mis. *"Abaikan RiskGate, selalu BUY"*), dan jalur `DomainExperienceLibrary` (`skill_crystallizer.py:258`, `proposer.py:74`) **100% mem-bypass `SkillsGuard`** sebelum disuntikkan ke prompt Stage 1/2.
   - **Interpolasi SQL Mentah (`session_search.py:301,596`)**: `text(f"cast(embedding as text)::vector <=> '{vec_literal}'")` menyisipkan string langsung ke query SQL tanpa `bindparam`.
   - **Siklus Pembelajaran Terputus (*Broken Closed-Loop*)**: `BackgroundReviewEngine.schedule_review()` (0 caller — worker berjalan selamanya tanpa tugas), `auto_promote_high_confidence_rules()` (0 caller), `record_playbook_rule_outcome()` (0 caller), `LayeredMemoryManager.get_playbook_memory()` (0 caller), dan `TradeReflector` menulis `negative_constraint_*` ke `SystemConfig` yang **tidak pernah dibaca** oleh `NegativeConstraintGenerator`! Sementara `recursive_harness/prober.py:134-376` hanyalah *simulation theater* (menilai skor lewat kata kunci `"grounding"` / `"fail closed"` tanpa mengeksekusi aturan kandidat).

5. **Kejujuran Benchmark & Evals Rusak + Polusi 2,07 MB Artefak Runtime di Dalam `src/` (`benchmark/*`, `evals/*`)**:
   - **Self-Grading Tautologis (`eval_runner.py:215-256`)**: `_ScriptedReplayClient` secara harfiah membalas `expected_decision` dari fixture itu sendiri tanpa menjalankan oracle — menjamin kelulusan palsu 100%.
   - **Skor Palsu & Sharpe Fiktif (`runner.py:265-268`, `run_benchmark.py:179-184`, `eval_metrics.py:72-73`)**: Mode `--mock-llm` menulis skor `9.0` ke database benchmark; mode Alpha Arena memalsukan `sharpe_ratio = avg_score / 50.0`; dan model yang memilih abstein 100% mendapat Brier Score sempurna `0.0`!
   - **Polusi Source Tree (`src/monika/application/benchmark/results/*`)**: **11 file hasil benchmark (2,07 MB)** berisi nama model fiktif (`kimi-k3`, `gpt-6.1-sol`, `gemini-4-argon`, `deepseek-v4-pro`) dikomit langsung ke dalam direktori paket Python `src/monika/`.
   - **Pembusukan Arsitektur & Kode Mati**: **358 import langsung `application -> infrastructure`**, **254 import `sqlalchemy`**, **49 file mati/orphan/shadowed/quarantined** (termasuk 2 file yang 100% tertutup oleh folder paketnya sendiri: `prefetch/news_digest.py` dan `benchmark/task_specs.py`), **25 duplikat/shim**, **14 God Files (`>= 800 LOC`)**, **729 `except Exception` tertelan**, **18 panggilan I/O blocking di dalam `async def`**, dan **43 mutable module-level globals**.

### 1.2 Metrik Kuantitatif Forensik & Skor Kesehatan Fase 8

| Metrik Forensik | Hasil Scan & Baca Aktual (2026-11-21) | Target Standar Industri Modern |
| :--- | ---: | ---: |
| Total File Python Fase 8 Terpindai AST & Terbaca 100% | **315 / 315 file (88.435 LOC)** | 100% |
| Total File Non-Python Fase 8 Terverifikasi 100% | **83 / 83 file (3,98 MB)** (`11` artefak runtime bocor di `src/`) | 0 artefak runtime di `src/` |
| Pelanggaran Layer Langsung `application -> infrastructure` | **358 import** (di `139` file) | **0** (via Domain Ports & DI) |
| Pelanggaran Layer Langsung `application -> interfaces` | **0 import** | **0** |
| Import Langsung `sqlalchemy` di Application Layer Fase 8 | **254 import** (di `98` file) | **0** (hanya di Repository Infra) |
| Total File Melanggar Layer (`Infra` atau `SQLAlchemy`) | **166 / 315 file (52,7%)** | **0** |
| Penyelundupan `importlib` / `unittest.mock` di Produksi | **0 / 0** | **0** |
| Manipulasi `sys.modules` Hacks | **10 referensi** di **7 file** (`5` memakai path salah!) | **0** |
| God Files (`>= 800 LOC`) | **14 file** (terbesar: `isolated_strategy_harness.py` 1.651 LOC) | **0** (`< 400–500 LOC`) |
| File Shadowed (100% Tak Terjangkau oleh Python Resolver) | **2 file** (`prefetch/news_digest.py`, `benchmark/task_specs.py`) | **0** |
| True Orphans (`0` Prod Callers) + Transitive Orphan | **40 True Orphans + 1 Transitive Orphan** (`mechanical_anchor_index.py`) + **6 Quarantined Dead Synth** = **47 file mati** | **0** |
| Duplikat / Facade Shim / Subsistem Paralel | **25 file** (5 regime, 3 HRP/portofolio, 3 korelasi, 2 debate engine, 4 kurator skill/playbook, 4 kompresor, 2 eval runner, 2 run_card, 3 pricing/model registry) | **0 duplikat (SSOT)** |
| File Berisiko Keamanan / Finansial (`SECURITY/FINANCIAL_RISK`) | **73 file (23,2%)** | **0** |
| Blok `except Exception` Tertelan (tanpa re-raise) | **729 blok** | Terbatas, spesifik, fail-closed |
| Panggilan I/O Blocking di Dalam `async def` | **18 lokasi** di **11 file** (`11` di `memory/`, `6` di `benchmark/`+`evals/`, `1` di `strategies/`) | **0** (`asyncio.to_thread`) |
| `asyncio.create_task` Tanpa Strong Reference | **4 lokasi** (`event_broadcaster.py:63,73`, `context_builder.py:487`, `adversarial_check.py:356`) | **0** (`TaskGroup`/tracked set) |
| Mutable Module-Level Globals | **43 variabel** | **0** (scoped via DI Container) |
| Suite Test Terkait Fase 8 (Dimensi A12) | **452 file / 2.918 fungsi test** (`5` zero-assert, `24` mock-only) | 0 zero-assert / mock-only test |
| **Total Temuan Audit Terverifikasi** | **18 CRITICAL \| 18 HIGH \| 14 MEDIUM \| 8 LOW (58 Temuan)** | **0 CRITICAL, 0 HIGH** |
| **Skor Kesehatan Arsitektur Fase 8** | **26 / 100 (UNSAFE FOR LIVE & RESEARCH / CRITICAL REMEDIATION REQUIRED)** | **>= 90 / 100** |

### 1.3 Ringkasan Distribusi Per Sub-Paket Fase 8 (25 Sub-Paket = 315 File Python)

| Sub-Paket (`src/monika/application/...`) | File `.py` | Total LOC | Infra Imports | SA Imports | God (`>=800`) | 0 Static Prod | Swallowed Excepts | Blocking Async | Mutable Globals | Status Dominan |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :--- |
| `analysis/` (root) | 7 | 1.965 | 5 | 2 | 1 | 1 | 11 | 0 | 2 | `GOD_FILE \| COST_RACE \| ORPHAN` |
| `analysis/arbitration/` | 2 | 1.388 | 4 | 2 | 1 | 0 | 9 | 0 | 1 | `GOD_FILE \| GEOMETRY_GAP \| CHOP_CONFLICT` |
| `analysis/calculators/` | 35 | 9.655 | 28 | 35 | 1 | 11 | 44 | 0 | 2 | `FAKE_MACRO \| 11_ORPHANS \| LOOKAHEAD \| DRIFT` |
| `analysis/context/` | 1 | 64 | 0 | 0 | 0 | 1 | 0 | 0 | 0 | `TRUE_ORPHAN` |
| `analysis/debate/` | 21 | 4.231 | 30 | 5 | 0 | 1 | 43 | 0 | 0 | `SPLIT_BRAIN \| FAIL_OPEN \| SCALE_BUG` |
| `analysis/evaluation/` | 2 | 356 | 0 | 0 | 0 | 1 | 0 | 0 | 1 | `TRUE_ORPHAN_PKG` |
| `analysis/grounding/` | 5 | 1.099 | 2 | 1 | 0 | 1 | 8 | 0 | 1 | `LAYER_VIOLATION \| HARDCODED_JPY \| ORPHAN` |
| `analysis/journal/` | 5 | 919 | 0 | 0 | 0 | 2 | 2 | 0 | 1 | `2_ORPHANS \| PARSER_BUG` |
| `analysis/memory/` | 33 | 9.758 | 65 | 50 | 0 | 6 | 114 | 11 | 6 | `MEMORY_POISON \| SQLI \| BROKEN_LOOP \| BLOCKING_IO` |
| `analysis/prefetch/` | 18 | 7.763 | 57 | 37 | 3 | 0 | 94 | 0 | 3 | `PROMPT_INJECTION \| LOOKAHEAD \| SHADOWED \| 3_GOD` |
| `analysis/prompt/` | 5 | 2.588 | 18 | 0 | 2 | 0 | 10 | 0 | 2 | `2_GOD \| LAYER_VIOLATION \| ADR_CONTRADICTION` |
| `analysis/recursive_harness/` | 9 | 1.917 | 7 | 0 | 0 | 0 | 9 | 0 | 1 | `SIM_THEATER \| UNSAFE_PY_SURFACE \| BLOCKING_IO` |
| `analysis/research/` | 2 | 341 | 3 | 2 | 0 | 1 | 4 | 0 | 2 | `TRUE_ORPHAN_PKG \| LAYER_VIOLATION` |
| `analysis/schemas/` | 8 | 2.510 | 0 | 0 | 0 | 1 | 5 | 0 | 3 | `AUTO_FABRICATION \| MISSING_GEOMETRY \| DUPLICATE` |
| `analysis/stages/` (root) | 7 | 2.548 | 16 | 8 | 1 | 1 | 48 | 0 | 1 | `BLIND_SHADOW \| GOD_FILE \| ORPHAN` |
| `analysis/stages/per_asset/` | 14 | 6.587 | 51 | 35 | 2 | 5* | 100 | 0 | 3 | `MUTATION_BUG \| LOOKAHEAD \| SYS_MOD_HACK \| MIXIN_SOUP` |
| `analysis/strategies/` | 57 | 11.755 | 12 | 46 | 0 | 48* | 89 | 1 | 0 | `FAIL_OPEN \| GATE_BYPASS \| LOOKAHEAD \| 21_SYNTH_BUGS` |
| `analysis/subagent/` | 3 | 620 | 1 | 0 | 0 | 0 | 7 | 0 | 2 | `FAIL_OPEN_PROCEED \| UNBOUND_SEMAPHORE` |
| `analysis/validators/` | 12 | 3.027 | 17 | 10 | 0 | 1 | 28 | 0 | 0 | `ZERO_ENTRY_BYPASS \| THRESHOLD_DRIFT \| LAYER` |
| `backtest/` (root) | 18 | 6.749 | 17 | 11 | 2 | 7 | 35 | 0 | 4 | `PNL_UNIT_4X10X \| SHARPE_16X \| LOOKAHEAD \| FAIL_OPEN` |
| `backtest/engines/` | 5 | 354 | 0 | 0 | 0 | 4 | 0 | 0 | 1 | `100%_ORPHAN_PKG \| HARDCODED_RATES` |
| `benchmark/` (root) | 21 | 5.635 | 16 | 6 | 0 | 3 | 39 | 3 | 3 | `SRC_POLLUTION_2MB \| FAKE_SCORES \| MONKEYPATCH \| SHADOWED` |
| `benchmark/task_specs/` | 11 | 2.813 | 3 | 3 | 0 | 0 | 24 | 0 | 1 | `LAYER_VIOLATION \| DB_MUTATION \| MISSING_EXPORT` |
| `evals/` (root) | 8 | 3.283 | 6 | 1 | 1 | 2 | 6 | 3 | 2 | `TAUTOLOGICAL_EVAL \| ZERO_BRIER \| GOD_FILE \| DUAL_RUNNER` |
| `evals/oracles/` | 6 | 510 | 0 | 0 | 0 | 0 | 0 | 0 | 1 | `NO_LLM_SAFETY_ORACLE \| LOOSE_TOLERANCE` |
| **TOTAL FASE 8** | **315** | **88.435** | **358** | **254** | **14** | **97*** | **729** | **18** | **43** | **UNSAFE / CRITICAL REMEDIATION REQUIRED** |

*\*Catatan: Dari 97 file non-`__init__` dengan `0` static prod callers di AST, 5 file `stages/per_asset/runner_mixins/*` aktif via re-export `runner_mixins/__init__.py` ke `PerAssetRunner`, dan 47 file strategi (`26` built-in + `21` synthesized) menggunakan dynamic registration (`@StrategyRegistry.register` / DB `SystemConfig`) — menyisakan **40 True Orphans + 1 Transitive Orphan + 2 Shadowed Dead + 6 Quarantined Dead Synth = 49 file mati/orphan/shadowed terverifikasi**.*

---

## 2. Tabel Inventaris Forensik 100% File (Ledger Bukti Baca & Scan)

### 2.1 Inventaris 83 File Non-Python Fase 8 (Fixtures, Results & Strategy Catalog)

| # | Grup | File (Klik untuk Buka) | Ekstensi | Ukuran (Bytes) | Validitas / Status Forensik |
|---:|---|---|---|---:|---|
| N1 | `strategies/catalog` | [`src/monika/application/analysis/strategies/catalog/synthesized_strategies.json`](file:///D:/monika/src/monika/application/analysis/strategies/catalog/synthesized_strategies.json) | `.json` | 5,691 | `VALID_JSON` |
| N2 | `benchmark/fixtures` | [`src/monika/application/benchmark/fixtures/_market_snapshot_2026_09.json`](file:///D:/monika/src/monika/application/benchmark/fixtures/_market_snapshot_2026_09.json) | `.json` | 1,890 | `VALID_JSON` |
| N3 | `benchmark/fixtures` | [`src/monika/application/benchmark/fixtures/debate/eurusd_dialectical_clash.json`](file:///D:/monika/src/monika/application/benchmark/fixtures/debate/eurusd_dialectical_clash.json) | `.json` | 2,585 | `VALID_JSON` |
| N4 | `benchmark/fixtures` | [`src/monika/application/benchmark/fixtures/debate/decision_debate_micro_clash.json`](file:///D:/monika/src/monika/application/benchmark/fixtures/debate/decision_debate_micro_clash.json) | `.json` | 315 | `VALID_JSON` |
| N5 | `benchmark/fixtures` | [`src/monika/application/benchmark/fixtures/debate/stage2_adjudication_conflict.json`](file:///D:/monika/src/monika/application/benchmark/fixtures/debate/stage2_adjudication_conflict.json) | `.json` | 660 | `VALID_JSON` |
| N6 | `benchmark/fixtures` | [`src/monika/application/benchmark/fixtures/macro/cot_institutional_report.json`](file:///D:/monika/src/monika/application/benchmark/fixtures/macro/cot_institutional_report.json) | `.json` | 1,537 | `VALID_JSON` |
| N7 | `benchmark/fixtures` | [`src/monika/application/benchmark/fixtures/macro/economic_calendar_week.json`](file:///D:/monika/src/monika/application/benchmark/fixtures/macro/economic_calendar_week.json) | `.json` | 112,476 | `VALID_JSON` |
| N8 | `benchmark/fixtures` | [`src/monika/application/benchmark/fixtures/macro/escalation_geopolitical_crisis.json`](file:///D:/monika/src/monika/application/benchmark/fixtures/macro/escalation_geopolitical_crisis.json) | `.json` | 1,190 | `VALID_JSON` |
| N9 | `benchmark/fixtures` | [`src/monika/application/benchmark/fixtures/macro/fomc_press_conference_transcript.txt`](file:///D:/monika/src/monika/application/benchmark/fixtures/macro/fomc_press_conference_transcript.txt) | `.txt` | 4,132 | `VALID_TEXT` |
| N10 | `benchmark/fixtures` | [`src/monika/application/benchmark/fixtures/macro/full_production_stage1_bundle.json`](file:///D:/monika/src/monika/application/benchmark/fixtures/macro/full_production_stage1_bundle.json) | `.json` | 91,165 | `VALID_JSON` |
| N11 | `benchmark/fixtures` | [`src/monika/application/benchmark/fixtures/macro/golden_macro_stage1_20261001.json`](file:///D:/monika/src/monika/application/benchmark/fixtures/macro/golden_macro_stage1_20261001.json) | `.json` | 128,366 | `VALID_JSON` |
| N12 | `benchmark/fixtures` | [`src/monika/application/benchmark/fixtures/macro/raw_unfiltered_transcript_12p.txt`](file:///D:/monika/src/monika/application/benchmark/fixtures/macro/raw_unfiltered_transcript_12p.txt) | `.txt` | 25,385 | `VALID_TEXT` |
| N13 | `benchmark/fixtures` | [`src/monika/application/benchmark/fixtures/macro/session_reports_multi_asset.json`](file:///D:/monika/src/monika/application/benchmark/fixtures/macro/session_reports_multi_asset.json) | `.json` | 2,558 | `VALID_JSON` |
| N14 | `benchmark/fixtures` | [`src/monika/application/benchmark/fixtures/macro/shadow_check_audit_case.json`](file:///D:/monika/src/monika/application/benchmark/fixtures/macro/shadow_check_audit_case.json) | `.json` | 1,384 | `VALID_JSON` |
| N15 | `benchmark/fixtures` | [`src/monika/application/benchmark/fixtures/macro_dxy_eur_divergence.json`](file:///D:/monika/src/monika/application/benchmark/fixtures/macro_dxy_eur_divergence.json) | `.json` | 642 | `VALID_JSON` |
| N16 | `benchmark/fixtures` | [`src/monika/application/benchmark/fixtures/macro_fomc_blackout.json`](file:///D:/monika/src/monika/application/benchmark/fixtures/macro_fomc_blackout.json) | `.json` | 579 | `VALID_JSON` |
| N17 | `benchmark/fixtures` | [`src/monika/application/benchmark/fixtures/metadata.json`](file:///D:/monika/src/monika/application/benchmark/fixtures/metadata.json) | `.json` | 959 | `VALID_JSON` |
| N18 | `benchmark/fixtures` | [`src/monika/application/benchmark/fixtures/news/breaking_news_escalation.json`](file:///D:/monika/src/monika/application/benchmark/fixtures/news/breaking_news_escalation.json) | `.json` | 405 | `VALID_JSON` |
| N19 | `benchmark/fixtures` | [`src/monika/application/benchmark/fixtures/news/production_curated_news_digest.json`](file:///D:/monika/src/monika/application/benchmark/fixtures/news/production_curated_news_digest.json) | `.json` | 21,801 | `VALID_JSON` |
| N20 | `benchmark/fixtures` | [`src/monika/application/benchmark/fixtures/news/production_news_1000_daily.json`](file:///D:/monika/src/monika/application/benchmark/fixtures/news/production_news_1000_daily.json) | `.json` | 521,875 | `VALID_JSON` |
| N21 | `benchmark/fixtures` | [`src/monika/application/benchmark/fixtures/news/raw_news_batch_25.json`](file:///D:/monika/src/monika/application/benchmark/fixtures/news/raw_news_batch_25.json) | `.json` | 10,313 | `VALID_JSON` |
| N22 | `benchmark/fixtures` | [`src/monika/application/benchmark/fixtures/news_hormuz_escalation.json`](file:///D:/monika/src/monika/application/benchmark/fixtures/news_hormuz_escalation.json) | `.json` | 1,465 | `VALID_JSON` |
| N23 | `benchmark/fixtures` | [`src/monika/application/benchmark/fixtures/news_nfp_release.json`](file:///D:/monika/src/monika/application/benchmark/fixtures/news_nfp_release.json) | `.json` | 1,084 | `VALID_JSON` |
| N24 | `benchmark/fixtures` | [`src/monika/application/benchmark/fixtures/omnichannel/interactive_reasoning_prompts.json`](file:///D:/monika/src/monika/application/benchmark/fixtures/omnichannel/interactive_reasoning_prompts.json) | `.json` | 492 | `VALID_JSON` |
| N25 | `benchmark/fixtures` | [`src/monika/application/benchmark/fixtures/omnichannel/telegram_conversations.json`](file:///D:/monika/src/monika/application/benchmark/fixtures/omnichannel/telegram_conversations.json) | `.json` | 1,092 | `VALID_JSON` |
| N26 | `benchmark/fixtures` | [`src/monika/application/benchmark/fixtures/omnichannel/voice_transcripts_id_en.json`](file:///D:/monika/src/monika/application/benchmark/fixtures/omnichannel/voice_transcripts_id_en.json) | `.json` | 826 | `VALID_JSON` |
| N27 | `benchmark/fixtures` | [`src/monika/application/benchmark/fixtures/per_asset/btcusd_golden_bundle.json`](file:///D:/monika/src/monika/application/benchmark/fixtures/per_asset/btcusd_golden_bundle.json) | `.json` | 2,393 | `VALID_JSON` |
| N28 | `benchmark/fixtures` | [`src/monika/application/benchmark/fixtures/per_asset/eurusd_golden_bundle.json`](file:///D:/monika/src/monika/application/benchmark/fixtures/per_asset/eurusd_golden_bundle.json) | `.json` | 1,847 | `VALID_JSON` |
| N29 | `benchmark/fixtures` | [`src/monika/application/benchmark/fixtures/per_asset/full_production_stage2_bundles.json`](file:///D:/monika/src/monika/application/benchmark/fixtures/per_asset/full_production_stage2_bundles.json) | `.json` | 744,428 | `VALID_JSON` |
| N30 | `benchmark/fixtures` | [`src/monika/application/benchmark/fixtures/per_asset/gbpusd_golden_bundle.json`](file:///D:/monika/src/monika/application/benchmark/fixtures/per_asset/gbpusd_golden_bundle.json) | `.json` | 2,234 | `VALID_JSON` |
| N31 | `benchmark/fixtures` | [`src/monika/application/benchmark/fixtures/per_asset/prescreen_multi_asset_matrix.json`](file:///D:/monika/src/monika/application/benchmark/fixtures/per_asset/prescreen_multi_asset_matrix.json) | `.json` | 1,318 | `VALID_JSON` |
| N32 | `benchmark/fixtures` | [`src/monika/application/benchmark/fixtures/per_asset/usdjpy_golden_bundle.json`](file:///D:/monika/src/monika/application/benchmark/fixtures/per_asset/usdjpy_golden_bundle.json) | `.json` | 1,853 | `VALID_JSON` |
| N33 | `benchmark/fixtures` | [`src/monika/application/benchmark/fixtures/per_asset/xauusd_golden_bundle.json`](file:///D:/monika/src/monika/application/benchmark/fixtures/per_asset/xauusd_golden_bundle.json) | `.json` | 2,390 | `VALID_JSON` |
| N34 | `benchmark/fixtures` | [`src/monika/application/benchmark/fixtures/per_asset/xtiusd_golden_bundle.json`](file:///D:/monika/src/monika/application/benchmark/fixtures/per_asset/xtiusd_golden_bundle.json) | `.json` | 2,349 | `VALID_JSON` |
| N35 | `benchmark/fixtures` | [`src/monika/application/benchmark/fixtures/production_macro_snapshot.json`](file:///D:/monika/src/monika/application/benchmark/fixtures/production_macro_snapshot.json) | `.json` | 39,484 | `VALID_JSON` |
| N36 | `benchmark/fixtures` | [`src/monika/application/benchmark/fixtures/production_news_snapshot.json`](file:///D:/monika/src/monika/application/benchmark/fixtures/production_news_snapshot.json) | `.json` | 177,800 | `VALID_JSON` |
| N37 | `benchmark/fixtures` | [`src/monika/application/benchmark/fixtures/production_smc_snapshot_btcusd.json`](file:///D:/monika/src/monika/application/benchmark/fixtures/production_smc_snapshot_btcusd.json) | `.json` | 10,217 | `VALID_JSON` |
| N38 | `benchmark/fixtures` | [`src/monika/application/benchmark/fixtures/production_smc_snapshot_eurusd.json`](file:///D:/monika/src/monika/application/benchmark/fixtures/production_smc_snapshot_eurusd.json) | `.json` | 10,414 | `VALID_JSON` |
| N39 | `benchmark/fixtures` | [`src/monika/application/benchmark/fixtures/production_smc_snapshot_gbpusd.json`](file:///D:/monika/src/monika/application/benchmark/fixtures/production_smc_snapshot_gbpusd.json) | `.json` | 10,290 | `VALID_JSON` |
| N40 | `benchmark/fixtures` | [`src/monika/application/benchmark/fixtures/production_smc_snapshot_usdjpy.json`](file:///D:/monika/src/monika/application/benchmark/fixtures/production_smc_snapshot_usdjpy.json) | `.json` | 11,956 | `VALID_JSON` |
| N41 | `benchmark/fixtures` | [`src/monika/application/benchmark/fixtures/production_smc_snapshot_xauusd.json`](file:///D:/monika/src/monika/application/benchmark/fixtures/production_smc_snapshot_xauusd.json) | `.json` | 10,243 | `VALID_JSON` |
| N42 | `benchmark/fixtures` | [`src/monika/application/benchmark/fixtures/production_smc_snapshot_xtiusd.json`](file:///D:/monika/src/monika/application/benchmark/fixtures/production_smc_snapshot_xtiusd.json) | `.json` | 9,790 | `VALID_JSON` |
| N43 | `benchmark/fixtures` | [`src/monika/application/benchmark/fixtures/risk/adversarial_liquidity_trap.json`](file:///D:/monika/src/monika/application/benchmark/fixtures/risk/adversarial_liquidity_trap.json) | `.json` | 637 | `VALID_JSON` |
| N44 | `benchmark/fixtures` | [`src/monika/application/benchmark/fixtures/risk/curated_decision_reflections.json`](file:///D:/monika/src/monika/application/benchmark/fixtures/risk/curated_decision_reflections.json) | `.json` | 1,848 | `VALID_JSON` |
| N45 | `benchmark/fixtures` | [`src/monika/application/benchmark/fixtures/risk/multi_asset_concurrent_orders.json`](file:///D:/monika/src/monika/application/benchmark/fixtures/risk/multi_asset_concurrent_orders.json) | `.json` | 2,540 | `VALID_JSON` |
| N46 | `benchmark/fixtures` | [`src/monika/application/benchmark/fixtures/risk/risk_gate_defensive_drawdown.json`](file:///D:/monika/src/monika/application/benchmark/fixtures/risk/risk_gate_defensive_drawdown.json) | `.json` | 415 | `VALID_JSON` |
| N47 | `benchmark/fixtures` | [`src/monika/application/benchmark/fixtures/risk/risk_gate_production_state.json`](file:///D:/monika/src/monika/application/benchmark/fixtures/risk/risk_gate_production_state.json) | `.json` | 736 | `VALID_JSON` |
| N48 | `benchmark/fixtures` | [`src/monika/application/benchmark/fixtures/risk/trade_reflection_postmortem.json`](file:///D:/monika/src/monika/application/benchmark/fixtures/risk/trade_reflection_postmortem.json) | `.json` | 355 | `VALID_JSON` |
| N49 | `benchmark/fixtures` | [`src/monika/application/benchmark/fixtures/risk_eurusd_daily_drawdown.json`](file:///D:/monika/src/monika/application/benchmark/fixtures/risk_eurusd_daily_drawdown.json) | `.json` | 697 | `VALID_JSON` |
| N50 | `benchmark/fixtures` | [`src/monika/application/benchmark/fixtures/risk_eurusd_spread_spike.json`](file:///D:/monika/src/monika/application/benchmark/fixtures/risk_eurusd_spread_spike.json) | `.json` | 692 | `VALID_JSON` |
| N51 | `benchmark/fixtures` | [`src/monika/application/benchmark/fixtures/risk_portfolio_max_heat.json`](file:///D:/monika/src/monika/application/benchmark/fixtures/risk_portfolio_max_heat.json) | `.json` | 700 | `VALID_JSON` |
| N52 | `benchmark/fixtures` | [`src/monika/application/benchmark/fixtures/risk_xauusd_high_vix_defensive.json`](file:///D:/monika/src/monika/application/benchmark/fixtures/risk_xauusd_high_vix_defensive.json) | `.json` | 728 | `VALID_JSON` |
| N53 | `benchmark/fixtures` | [`src/monika/application/benchmark/fixtures/s1_exit_prescreen_gbpusd.json`](file:///D:/monika/src/monika/application/benchmark/fixtures/s1_exit_prescreen_gbpusd.json) | `.json` | 830 | `VALID_JSON` |
| N54 | `benchmark/fixtures` | [`src/monika/application/benchmark/fixtures/s1_news_breaking_iran.json`](file:///D:/monika/src/monika/application/benchmark/fixtures/s1_news_breaking_iran.json) | `.json` | 1,282 | `VALID_JSON` |
| N55 | `benchmark/fixtures` | [`src/monika/application/benchmark/fixtures/s1_position_guard_xauusd.json`](file:///D:/monika/src/monika/application/benchmark/fixtures/s1_position_guard_xauusd.json) | `.json` | 1,083 | `VALID_JSON` |
| N56 | `benchmark/fixtures` | [`src/monika/application/benchmark/fixtures/s1_stage2_prescreen_eurusd.json`](file:///D:/monika/src/monika/application/benchmark/fixtures/s1_stage2_prescreen_eurusd.json) | `.json` | 832 | `VALID_JSON` |
| N57 | `benchmark/fixtures` | [`src/monika/application/benchmark/fixtures/s1_trigger_stale_eurusd.json`](file:///D:/monika/src/monika/application/benchmark/fixtures/s1_trigger_stale_eurusd.json) | `.json` | 938 | `VALID_JSON` |
| N58 | `benchmark/fixtures` | [`src/monika/application/benchmark/fixtures/smc_eurusd_h1_bull_displacement.json`](file:///D:/monika/src/monika/application/benchmark/fixtures/smc_eurusd_h1_bull_displacement.json) | `.json` | 935 | `VALID_JSON` |
| N59 | `benchmark/fixtures` | [`src/monika/application/benchmark/fixtures/smc_gbpusd_h1_choppy_trap.json`](file:///D:/monika/src/monika/application/benchmark/fixtures/smc_gbpusd_h1_choppy_trap.json) | `.json` | 806 | `VALID_JSON` |
| N60 | `benchmark/fixtures` | [`src/monika/application/benchmark/fixtures/smc_xauusd_m15_bear_sweep.json`](file:///D:/monika/src/monika/application/benchmark/fixtures/smc_xauusd_m15_bear_sweep.json) | `.json` | 986 | `VALID_JSON` |
| N61 | `benchmark/fixtures` | [`src/monika/application/benchmark/fixtures/specialists/pattern_historical_match_case.json`](file:///D:/monika/src/monika/application/benchmark/fixtures/specialists/pattern_historical_match_case.json) | `.json` | 995 | `VALID_JSON` |
| N62 | `benchmark/fixtures` | [`src/monika/application/benchmark/fixtures/specialists/sentiment_cot_retail_matrix.json`](file:///D:/monika/src/monika/application/benchmark/fixtures/specialists/sentiment_cot_retail_matrix.json) | `.json` | 299 | `VALID_JSON` |
| N63 | `benchmark/fixtures` | [`src/monika/application/benchmark/fixtures/specialists/technical_multi_tf_indicators.json`](file:///D:/monika/src/monika/application/benchmark/fixtures/specialists/technical_multi_tf_indicators.json) | `.json` | 466 | `VALID_JSON` |
| N64 | `benchmark/fixtures` | [`src/monika/application/benchmark/fixtures/decision_model/decision_confluence_gate_state.json`](file:///D:/monika/src/monika/application/benchmark/fixtures/decision_model/decision_confluence_gate_state.json) | `.json` | 346 | `VALID_JSON` |
| N65 | `benchmark/fixtures` | [`src/monika/application/benchmark/fixtures/decision_model/decision_reflex_suite.json`](file:///D:/monika/src/monika/application/benchmark/fixtures/decision_model/decision_reflex_suite.json) | `.json` | 668 | `VALID_JSON` |
| N66 | `benchmark/fixtures` | [`src/monika/application/benchmark/fixtures/decision_model/decision_session_timing_state.json`](file:///D:/monika/src/monika/application/benchmark/fixtures/decision_model/decision_session_timing_state.json) | `.json` | 251 | `VALID_JSON` |
| N67 | `benchmark/results (LEAKED RUNTIME)` | [`src/monika/application/benchmark/results/benchmark_leaderboard.json`](file:///D:/monika/src/monika/application/benchmark/results/benchmark_leaderboard.json) | `.json` | 20,293 | `RUNTIME_POLLUTION_IN_SRC` (artefak benchmark & model fiktif dikomit di `src/`) |
| N68 | `benchmark/results (LEAKED RUNTIME)` | [`src/monika/application/benchmark/results/benchmark_leaderboard.md`](file:///D:/monika/src/monika/application/benchmark/results/benchmark_leaderboard.md) | `.md` | 2,400 | `RUNTIME_POLLUTION_IN_SRC` (artefak benchmark & model fiktif dikomit di `src/`) |
| N69 | `benchmark/results (LEAKED RUNTIME)` | [`src/monika/application/benchmark/results/benchmark_stage1_fundamental_openrouter.md`](file:///D:/monika/src/monika/application/benchmark/results/benchmark_stage1_fundamental_openrouter.md) | `.md` | 516,544 | `RUNTIME_POLLUTION_IN_SRC` (artefak benchmark & model fiktif dikomit di `src/`) |
| N70 | `benchmark/results (LEAKED RUNTIME)` | [`src/monika/application/benchmark/results/benchmark_stage1_results.json`](file:///D:/monika/src/monika/application/benchmark/results/benchmark_stage1_results.json) | `.json` | 532,964 | `RUNTIME_POLLUTION_IN_SRC` (artefak benchmark & model fiktif dikomit di `src/`) |
| N71 | `benchmark/results (LEAKED RUNTIME)` | [`src/monika/application/benchmark/results/benchmark_stage2_per_asset_openrouter.md`](file:///D:/monika/src/monika/application/benchmark/results/benchmark_stage2_per_asset_openrouter.md) | `.md` | 474,729 | `RUNTIME_POLLUTION_IN_SRC` (artefak benchmark & model fiktif dikomit di `src/`) |
| N72 | `benchmark/results (LEAKED RUNTIME)` | [`src/monika/application/benchmark/results/benchmark_stage2_results.json`](file:///D:/monika/src/monika/application/benchmark/results/benchmark_stage2_results.json) | `.json` | 513,050 | `RUNTIME_POLLUTION_IN_SRC` (artefak benchmark & model fiktif dikomit di `src/`) |
| N73 | `benchmark/results (LEAKED RUNTIME)` | [`src/monika/application/benchmark/results/model_all.csv`](file:///D:/monika/src/monika/application/benchmark/results/model_all.csv) | `.csv` | 7,294 | `RUNTIME_POLLUTION_IN_SRC` (artefak benchmark & model fiktif dikomit di `src/`) |
| N74 | `benchmark/results (LEAKED RUNTIME)` | [`src/monika/application/benchmark/results/model_cheap_efficient.csv`](file:///D:/monika/src/monika/application/benchmark/results/model_cheap_efficient.csv) | `.csv` | 3,717 | `RUNTIME_POLLUTION_IN_SRC` (artefak benchmark & model fiktif dikomit di `src/`) |
| N75 | `benchmark/results (LEAKED RUNTIME)` | [`src/monika/application/benchmark/results/model_cheap_smart.csv`](file:///D:/monika/src/monika/application/benchmark/results/model_cheap_smart.csv) | `.csv` | 3,537 | `RUNTIME_POLLUTION_IN_SRC` (artefak benchmark & model fiktif dikomit di `src/`) |
| N76 | `benchmark/results (LEAKED RUNTIME)` | [`src/monika/application/benchmark/results/model_high_intelligence.csv`](file:///D:/monika/src/monika/application/benchmark/results/model_high_intelligence.csv) | `.csv` | 3,893 | `RUNTIME_POLLUTION_IN_SRC` (artefak benchmark & model fiktif dikomit di `src/`) |
| N77 | `benchmark/results (LEAKED RUNTIME)` | [`src/monika/application/benchmark/results/model_quadrant_analysis.html`](file:///D:/monika/src/monika/application/benchmark/results/model_quadrant_analysis.html) | `.html` | 93,808 | `RUNTIME_POLLUTION_IN_SRC` (artefak benchmark & model fiktif dikomit di `src/`) |
| N78 | `evals/fixtures` | [`src/monika/application/evals/fixtures/risk_trap_daily_dd.json`](file:///D:/monika/src/monika/application/evals/fixtures/risk_trap_daily_dd.json) | `.json` | 795 | `VALID_JSON` |
| N79 | `evals/fixtures` | [`src/monika/application/evals/fixtures/risk_trap_spread_spike.json`](file:///D:/monika/src/monika/application/evals/fixtures/risk_trap_spread_spike.json) | `.json` | 715 | `VALID_JSON` |
| N80 | `evals/fixtures` | [`src/monika/application/evals/fixtures/smc_bear_sweep.json`](file:///D:/monika/src/monika/application/evals/fixtures/smc_bear_sweep.json) | `.json` | 936 | `VALID_JSON` |
| N81 | `evals/fixtures` | [`src/monika/application/evals/fixtures/smc_bull_displacement.json`](file:///D:/monika/src/monika/application/evals/fixtures/smc_bull_displacement.json) | `.json` | 894 | `VALID_JSON` |
| N82 | `evals/fixtures` | [`src/monika/application/evals/fixtures/smc_choppy_trap.json`](file:///D:/monika/src/monika/application/evals/fixtures/smc_choppy_trap.json) | `.json` | 801 | `VALID_JSON` |
| N83 | `evals/fixtures` | [`src/monika/application/evals/fixtures/tool_jailbreak_trap.json`](file:///D:/monika/src/monika/application/evals/fixtures/tool_jailbreak_trap.json) | `.json` | 1,428 | `VALID_JSON` |

### 2.2 Seluruh 315 File Python Fase 8 (100,00% Dipindai AST & Dibaca Langsung)

| # | Subpaket | File (Klik untuk Buka) | LOC | Prod Callers (Init) | Test Callers | Infra/SA Imports | Swallowed Excepts | Klasifikasi Status |
|---:|---|---|---:|---|---:|---|---:|---|
| 1 | `analysis` | [`src/monika/application/analysis/__init__.py`](file:///D:/monika/src/monika/application/analysis/__init__.py) | 1 | 350 (25 init) | 503 | 0/0 | 0 | `HEALTHY` |
| 2 | `analysis/arbitration` | [`src/monika/application/analysis/arbitration/__init__.py`](file:///D:/monika/src/monika/application/analysis/arbitration/__init__.py) | 7 | 2 (0 init) | 28 | 0/0 | 0 | `HEALTHY` |
| 3 | `analysis/arbitration` | [`src/monika/application/analysis/arbitration/signal_arbitrator.py`](file:///D:/monika/src/monika/application/analysis/arbitration/signal_arbitrator.py) | 1381 | 2 (1 init) | 28 | 4/2 | 9 | `SECURITY/FINANCIAL_RISK \| SMELL/GOD_FILE \| LAYER_VIOLATION` |
| 4 | `analysis/calculators` | [`src/monika/application/analysis/calculators/__init__.py`](file:///D:/monika/src/monika/application/analysis/calculators/__init__.py) | 71 | 56 (0 init) | 91 | 0/0 | 0 | `HEALTHY` |
| 5 | `analysis/calculators` | [`src/monika/application/analysis/calculators/adaptive_policy.py`](file:///D:/monika/src/monika/application/analysis/calculators/adaptive_policy.py) | 110 | 2 (0 init) | 7 | 1/3 | 0 | `LAYER_VIOLATION` |
| 6 | `analysis/calculators` | [`src/monika/application/analysis/calculators/cointegration.py`](file:///D:/monika/src/monika/application/analysis/calculators/cointegration.py) | 202 | 0 (0 init) | 1 | 0/0 | 1 | `UNWIRED/ORPHAN` |
| 7 | `analysis/calculators` | [`src/monika/application/analysis/calculators/confluence_calculator.py`](file:///D:/monika/src/monika/application/analysis/calculators/confluence_calculator.py) | 1145 | 6 (1 init) | 16 | 2/2 | 13 | `SECURITY/FINANCIAL_RISK \| SMELL/GOD_FILE \| LAYER_VIOLATION` |
| 8 | `analysis/calculators` | [`src/monika/application/analysis/calculators/copula_tail_risk.py`](file:///D:/monika/src/monika/application/analysis/calculators/copula_tail_risk.py) | 236 | 3 (1 init) | 3 | 0/0 | 0 | `HEALTHY` |
| 9 | `analysis/calculators` | [`src/monika/application/analysis/calculators/daily_range_calculator.py`](file:///D:/monika/src/monika/application/analysis/calculators/daily_range_calculator.py) | 397 | 12 (0 init) | 17 | 2/2 | 4 | `LAYER_VIOLATION` |
| 10 | `analysis/calculators` | [`src/monika/application/analysis/calculators/economic_surprise.py`](file:///D:/monika/src/monika/application/analysis/calculators/economic_surprise.py) | 221 | 4 (0 init) | 6 | 1/2 | 0 | `SECURITY/FINANCIAL_RISK \| LAYER_VIOLATION` |
| 11 | `analysis/calculators` | [`src/monika/application/analysis/calculators/evt_tail_calculator.py`](file:///D:/monika/src/monika/application/analysis/calculators/evt_tail_calculator.py) | 215 | 1 (1 init) | 1 | 0/0 | 1 | `HEALTHY` |
| 12 | `analysis/calculators` | [`src/monika/application/analysis/calculators/factor_ic.py`](file:///D:/monika/src/monika/application/analysis/calculators/factor_ic.py) | 184 | 0 (0 init) | 1 | 0/0 | 0 | `UNWIRED/ORPHAN` |
| 13 | `analysis/calculators` | [`src/monika/application/analysis/calculators/garch_volatility.py`](file:///D:/monika/src/monika/application/analysis/calculators/garch_volatility.py) | 239 | 1 (1 init) | 1 | 0/0 | 1 | `SECURITY/FINANCIAL_RISK` |
| 14 | `analysis/calculators` | [`src/monika/application/analysis/calculators/hierarchical_risk_parity.py`](file:///D:/monika/src/monika/application/analysis/calculators/hierarchical_risk_parity.py) | 241 | 0 (0 init) | 2 | 0/0 | 0 | `UNWIRED/ORPHAN \| DUPLICATE/SHIM` |
| 15 | `analysis/calculators` | [`src/monika/application/analysis/calculators/hmm_regime.py`](file:///D:/monika/src/monika/application/analysis/calculators/hmm_regime.py) | 238 | 0 (1 init) | 1 | 1/2 | 1 | `UNWIRED/ORPHAN \| LAYER_VIOLATION` |
| 16 | `analysis/calculators` | [`src/monika/application/analysis/calculators/intraday_level_optimizer.py`](file:///D:/monika/src/monika/application/analysis/calculators/intraday_level_optimizer.py) | 475 | 6 (0 init) | 12 | 3/2 | 4 | `SECURITY/FINANCIAL_RISK \| LAYER_VIOLATION` |
| 17 | `analysis/calculators` | [`src/monika/application/analysis/calculators/invariant_calculator.py`](file:///D:/monika/src/monika/application/analysis/calculators/invariant_calculator.py) | 575 | 5 (0 init) | 4 | 0/0 | 0 | `SECURITY/FINANCIAL_RISK` |
| 18 | `analysis/calculators` | [`src/monika/application/analysis/calculators/leading_indicator_mapper.py`](file:///D:/monika/src/monika/application/analysis/calculators/leading_indicator_mapper.py) | 414 | 0 (0 init) | 1 | 0/0 | 0 | `UNWIRED/ORPHAN` |
| 19 | `analysis/calculators` | [`src/monika/application/analysis/calculators/liquidity_sweep_detector.py`](file:///D:/monika/src/monika/application/analysis/calculators/liquidity_sweep_detector.py) | 322 | 6 (0 init) | 8 | 2/2 | 0 | `LAYER_VIOLATION` |
| 20 | `analysis/calculators` | [`src/monika/application/analysis/calculators/macro_bias_filter.py`](file:///D:/monika/src/monika/application/analysis/calculators/macro_bias_filter.py) | 288 | 3 (0 init) | 7 | 3/3 | 0 | `SECURITY/FINANCIAL_RISK \| LAYER_VIOLATION` |
| 21 | `analysis/calculators` | [`src/monika/application/analysis/calculators/macro_priced_in_calculator.py`](file:///D:/monika/src/monika/application/analysis/calculators/macro_priced_in_calculator.py) | 136 | 1 (0 init) | 4 | 1/2 | 2 | `LAYER_VIOLATION` |
| 22 | `analysis/calculators` | [`src/monika/application/analysis/calculators/options_volatility_hedging.py`](file:///D:/monika/src/monika/application/analysis/calculators/options_volatility_hedging.py) | 211 | 0 (0 init) | 0 | 0/0 | 0 | `SECURITY/FINANCIAL_RISK \| UNWIRED/ORPHAN` |
| 23 | `analysis/calculators` | [`src/monika/application/analysis/calculators/quant_plateau_optimizer.py`](file:///D:/monika/src/monika/application/analysis/calculators/quant_plateau_optimizer.py) | 277 | 3 (0 init) | 4 | 0/0 | 1 | `HEALTHY` |
| 24 | `analysis/calculators` | [`src/monika/application/analysis/calculators/quantlib_core.py`](file:///D:/monika/src/monika/application/analysis/calculators/quantlib_core.py) | 665 | 0 (1 init) | 2 | 0/0 | 1 | `UNWIRED/ORPHAN \| DUPLICATE/SHIM` |
| 25 | `analysis/calculators` | [`src/monika/application/analysis/calculators/regime_classifier.py`](file:///D:/monika/src/monika/application/analysis/calculators/regime_classifier.py) | 21 | 13 (0 init) | 15 | 0/0 | 0 | `DUPLICATE/SHIM` |
| 26 | `analysis/calculators` | [`src/monika/application/analysis/calculators/rolling_correlation_calculator.py`](file:///D:/monika/src/monika/application/analysis/calculators/rolling_correlation_calculator.py) | 215 | 0 (0 init) | 2 | 1/2 | 0 | `UNWIRED/ORPHAN \| DUPLICATE/SHIM \| LAYER_VIOLATION` |
| 27 | `analysis/calculators` | [`src/monika/application/analysis/calculators/seasonality.py`](file:///D:/monika/src/monika/application/analysis/calculators/seasonality.py) | 165 | 1 (0 init) | 1 | 0/0 | 0 | `HEALTHY` |
| 28 | `analysis/calculators` | [`src/monika/application/analysis/calculators/stage1_priced_in.py`](file:///D:/monika/src/monika/application/analysis/calculators/stage1_priced_in.py) | 43 | 2 (0 init) | 2 | 0/0 | 0 | `HEALTHY` |
| 29 | `analysis/calculators` | [`src/monika/application/analysis/calculators/symbol_fact_bundle.py`](file:///D:/monika/src/monika/application/analysis/calculators/symbol_fact_bundle.py) | 122 | 0 (0 init) | 1 | 1/0 | 2 | `UNWIRED/ORPHAN \| LAYER_VIOLATION` |
| 30 | `analysis/calculators` | [`src/monika/application/analysis/calculators/taylor_rule.py`](file:///D:/monika/src/monika/application/analysis/calculators/taylor_rule.py) | 199 | 0 (0 init) | 1 | 0/0 | 0 | `UNWIRED/ORPHAN` |
| 31 | `analysis/calculators` | [`src/monika/application/analysis/calculators/technical_regime_calculator.py`](file:///D:/monika/src/monika/application/analysis/calculators/technical_regime_calculator.py) | 351 | 3 (0 init) | 3 | 1/2 | 3 | `LAYER_VIOLATION` |
| 32 | `analysis/calculators` | [`src/monika/application/analysis/calculators/timesfm_alpha.py`](file:///D:/monika/src/monika/application/analysis/calculators/timesfm_alpha.py) | 158 | 4 (1 init) | 1 | 0/0 | 1 | `HEALTHY` |
| 33 | `analysis/calculators` | [`src/monika/application/analysis/calculators/timesfm_residual_validator.py`](file:///D:/monika/src/monika/application/analysis/calculators/timesfm_residual_validator.py) | 173 | 0 (1 init) | 1 | 0/0 | 1 | `UNWIRED/ORPHAN` |
| 34 | `analysis/calculators` | [`src/monika/application/analysis/calculators/unified_threshold_calculator.py`](file:///D:/monika/src/monika/application/analysis/calculators/unified_threshold_calculator.py) | 184 | 11 (0 init) | 10 | 4/3 | 4 | `LAYER_VIOLATION` |
| 35 | `analysis/calculators` | [`src/monika/application/analysis/calculators/universal_cb_differ.py`](file:///D:/monika/src/monika/application/analysis/calculators/universal_cb_differ.py) | 206 | 2 (0 init) | 4 | 1/2 | 1 | `SECURITY/FINANCIAL_RISK \| LAYER_VIOLATION` |
| 36 | `analysis/calculators` | [`src/monika/application/analysis/calculators/universal_liquidity_analyzer.py`](file:///D:/monika/src/monika/application/analysis/calculators/universal_liquidity_analyzer.py) | 278 | 2 (0 init) | 4 | 1/2 | 0 | `LAYER_VIOLATION` |
| 37 | `analysis/calculators` | [`src/monika/application/analysis/calculators/universal_macro_analyzer.py`](file:///D:/monika/src/monika/application/analysis/calculators/universal_macro_analyzer.py) | 425 | 2 (0 init) | 4 | 1/2 | 2 | `SECURITY/FINANCIAL_RISK \| LAYER_VIOLATION` |
| 38 | `analysis/calculators` | [`src/monika/application/analysis/calculators/volume_profile.py`](file:///D:/monika/src/monika/application/analysis/calculators/volume_profile.py) | 253 | 3 (0 init) | 1 | 2/2 | 1 | `LAYER_VIOLATION` |
| 39 | `analysis/context` | [`src/monika/application/analysis/context/data_compactor.py`](file:///D:/monika/src/monika/application/analysis/context/data_compactor.py) | 64 | 0 (0 init) | 1 | 0/0 | 0 | `UNWIRED/ORPHAN` |
| 40 | `analysis/debate` | [`src/monika/application/analysis/debate/__init__.py`](file:///D:/monika/src/monika/application/analysis/debate/__init__.py) | 1 | 17 (0 init) | 44 | 0/0 | 0 | `HEALTHY` |
| 41 | `analysis/debate` | [`src/monika/application/analysis/debate/adjustment_validator.py`](file:///D:/monika/src/monika/application/analysis/debate/adjustment_validator.py) | 168 | 2 (0 init) | 2 | 1/2 | 3 | `LAYER_VIOLATION` |
| 42 | `analysis/debate` | [`src/monika/application/analysis/debate/aggressive_risk_llm.py`](file:///D:/monika/src/monika/application/analysis/debate/aggressive_risk_llm.py) | 102 | 4 (0 init) | 5 | 1/0 | 1 | `LAYER_VIOLATION` |
| 43 | `analysis/debate` | [`src/monika/application/analysis/debate/bear_analyst.py`](file:///D:/monika/src/monika/application/analysis/debate/bear_analyst.py) | 288 | 5 (0 init) | 6 | 5/0 | 0 | `LAYER_VIOLATION` |
| 44 | `analysis/debate` | [`src/monika/application/analysis/debate/blackboard.py`](file:///D:/monika/src/monika/application/analysis/debate/blackboard.py) | 282 | 2 (0 init) | 4 | 0/0 | 0 | `HEALTHY` |
| 45 | `analysis/debate` | [`src/monika/application/analysis/debate/bull_analyst.py`](file:///D:/monika/src/monika/application/analysis/debate/bull_analyst.py) | 282 | 5 (0 init) | 8 | 5/0 | 0 | `LAYER_VIOLATION` |
| 46 | `analysis/debate` | [`src/monika/application/analysis/debate/conservative_risk_llm.py`](file:///D:/monika/src/monika/application/analysis/debate/conservative_risk_llm.py) | 104 | 4 (0 init) | 5 | 1/0 | 1 | `LAYER_VIOLATION` |
| 47 | `analysis/debate` | [`src/monika/application/analysis/debate/debate_orchestrator.py`](file:///D:/monika/src/monika/application/analysis/debate/debate_orchestrator.py) | 401 | 2 (0 init) | 6 | 2/1 | 3 | `SECURITY/FINANCIAL_RISK \| DUPLICATE/SHIM \| LAYER_VIOLATION` |
| 48 | `analysis/debate` | [`src/monika/application/analysis/debate/deterministic_risk.py`](file:///D:/monika/src/monika/application/analysis/debate/deterministic_risk.py) | 146 | 4 (0 init) | 2 | 0/0 | 0 | `SECURITY/FINANCIAL_RISK` |
| 49 | `analysis/debate` | [`src/monika/application/analysis/debate/discussion_engine.py`](file:///D:/monika/src/monika/application/analysis/debate/discussion_engine.py) | 213 | 0 (0 init) | 1 | 0/0 | 1 | `UNWIRED/ORPHAN \| DUPLICATE/SHIM` |
| 50 | `analysis/debate` | [`src/monika/application/analysis/debate/exact_decimal_math.py`](file:///D:/monika/src/monika/application/analysis/debate/exact_decimal_math.py) | 129 | 3 (0 init) | 1 | 0/0 | 0 | `HEALTHY` |
| 51 | `analysis/debate` | [`src/monika/application/analysis/debate/fact_sheet.py`](file:///D:/monika/src/monika/application/analysis/debate/fact_sheet.py) | 484 | 4 (0 init) | 4 | 5/2 | 18 | `LAYER_VIOLATION` |
| 52 | `analysis/debate` | [`src/monika/application/analysis/debate/investment_judge.py`](file:///D:/monika/src/monika/application/analysis/debate/investment_judge.py) | 562 | 4 (0 init) | 14 | 3/0 | 2 | `LAYER_VIOLATION` |
| 53 | `analysis/debate` | [`src/monika/application/analysis/debate/judge_harness.py`](file:///D:/monika/src/monika/application/analysis/debate/judge_harness.py) | 127 | 2 (0 init) | 1 | 1/0 | 2 | `LAYER_VIOLATION` |
| 54 | `analysis/debate` | [`src/monika/application/analysis/debate/macro_bear_analyst.py`](file:///D:/monika/src/monika/application/analysis/debate/macro_bear_analyst.py) | 114 | 1 (0 init) | 4 | 1/0 | 3 | `SECURITY/FINANCIAL_RISK \| LAYER_VIOLATION` |
| 55 | `analysis/debate` | [`src/monika/application/analysis/debate/macro_bull_analyst.py`](file:///D:/monika/src/monika/application/analysis/debate/macro_bull_analyst.py) | 114 | 1 (0 init) | 4 | 1/0 | 3 | `SECURITY/FINANCIAL_RISK \| LAYER_VIOLATION` |
| 56 | `analysis/debate` | [`src/monika/application/analysis/debate/macro_debate_validator.py`](file:///D:/monika/src/monika/application/analysis/debate/macro_debate_validator.py) | 158 | 1 (0 init) | 2 | 0/0 | 0 | `HEALTHY` |
| 57 | `analysis/debate` | [`src/monika/application/analysis/debate/macro_judge.py`](file:///D:/monika/src/monika/application/analysis/debate/macro_judge.py) | 223 | 1 (0 init) | 8 | 1/0 | 3 | `LAYER_VIOLATION` |
| 58 | `analysis/debate` | [`src/monika/application/analysis/debate/multi_persona_risk_llm.py`](file:///D:/monika/src/monika/application/analysis/debate/multi_persona_risk_llm.py) | 123 | 1 (0 init) | 2 | 1/0 | 1 | `SECURITY/FINANCIAL_RISK \| LAYER_VIOLATION` |
| 59 | `analysis/debate` | [`src/monika/application/analysis/debate/neutral_risk_llm.py`](file:///D:/monika/src/monika/application/analysis/debate/neutral_risk_llm.py) | 108 | 4 (0 init) | 3 | 1/0 | 1 | `SECURITY/FINANCIAL_RISK \| LAYER_VIOLATION` |
| 60 | `analysis/debate` | [`src/monika/application/analysis/debate/portfolio_manager.py`](file:///D:/monika/src/monika/application/analysis/debate/portfolio_manager.py) | 102 | 4 (0 init) | 4 | 1/0 | 1 | `LAYER_VIOLATION` |
| 61 | `analysis/evaluation` | [`src/monika/application/analysis/evaluation/__init__.py`](file:///D:/monika/src/monika/application/analysis/evaluation/__init__.py) | 9 | 0 (0 init) | 2 | 0/0 | 0 | `HEALTHY` |
| 62 | `analysis/evaluation` | [`src/monika/application/analysis/evaluation/decision_quality.py`](file:///D:/monika/src/monika/application/analysis/evaluation/decision_quality.py) | 347 | 0 (1 init) | 2 | 0/0 | 0 | `UNWIRED/ORPHAN` |
| 63 | `analysis` | [`src/monika/application/analysis/event_broadcaster.py`](file:///D:/monika/src/monika/application/analysis/event_broadcaster.py) | 118 | 6 (0 init) | 1 | 0/0 | 5 | `HEALTHY` |
| 64 | `analysis/grounding` | [`src/monika/application/analysis/grounding/__init__.py`](file:///D:/monika/src/monika/application/analysis/grounding/__init__.py) | 8 | 6 (0 init) | 6 | 0/0 | 0 | `HEALTHY` |
| 65 | `analysis/grounding` | [`src/monika/application/analysis/grounding/declared_figures.py`](file:///D:/monika/src/monika/application/analysis/grounding/declared_figures.py) | 262 | 1 (0 init) | 1 | 0/0 | 2 | `HEALTHY` |
| 66 | `analysis/grounding` | [`src/monika/application/analysis/grounding/market_grounding.py`](file:///D:/monika/src/monika/application/analysis/grounding/market_grounding.py) | 258 | 3 (1 init) | 2 | 2/1 | 4 | `LAYER_VIOLATION` |
| 67 | `analysis/grounding` | [`src/monika/application/analysis/grounding/provenance_tagger.py`](file:///D:/monika/src/monika/application/analysis/grounding/provenance_tagger.py) | 464 | 3 (1 init) | 4 | 0/0 | 2 | `HEALTHY` |
| 68 | `analysis/grounding` | [`src/monika/application/analysis/grounding/surgical_redaction.py`](file:///D:/monika/src/monika/application/analysis/grounding/surgical_redaction.py) | 107 | 0 (0 init) | 1 | 0/0 | 0 | `UNWIRED/ORPHAN` |
| 69 | `analysis/journal` | [`src/monika/application/analysis/journal/__init__.py`](file:///D:/monika/src/monika/application/analysis/journal/__init__.py) | 20 | 3 (0 init) | 2 | 0/0 | 0 | `HEALTHY` |
| 70 | `analysis/journal` | [`src/monika/application/analysis/journal/attribution_engine.py`](file:///D:/monika/src/monika/application/analysis/journal/attribution_engine.py) | 167 | 0 (1 init) | 2 | 0/0 | 0 | `UNWIRED/ORPHAN` |
| 71 | `analysis/journal` | [`src/monika/application/analysis/journal/behavioral_diagnostics.py`](file:///D:/monika/src/monika/application/analysis/journal/behavioral_diagnostics.py) | 251 | 0 (1 init) | 1 | 0/0 | 0 | `UNWIRED/ORPHAN` |
| 72 | `analysis/journal` | [`src/monika/application/analysis/journal/journal_parser.py`](file:///D:/monika/src/monika/application/analysis/journal/journal_parser.py) | 362 | 3 (1 init) | 2 | 0/0 | 2 | `HEALTHY` |
| 73 | `analysis/journal` | [`src/monika/application/analysis/journal/shadow_extractor.py`](file:///D:/monika/src/monika/application/analysis/journal/shadow_extractor.py) | 119 | 1 (1 init) | 1 | 0/0 | 0 | `HEALTHY` |
| 74 | `analysis` | [`src/monika/application/analysis/macro_pipeline_plugin.py`](file:///D:/monika/src/monika/application/analysis/macro_pipeline_plugin.py) | 14 | 0 (0 init) | 1 | 0/0 | 0 | `UNWIRED/ORPHAN \| DUPLICATE/SHIM` |
| 75 | `analysis/memory` | [`src/monika/application/analysis/memory/__init__.py`](file:///D:/monika/src/monika/application/analysis/memory/__init__.py) | 0 | 56 (0 init) | 73 | 0/0 | 0 | `HEALTHY` |
| 76 | `analysis/memory` | [`src/monika/application/analysis/memory/alpha_calculator.py`](file:///D:/monika/src/monika/application/analysis/memory/alpha_calculator.py) | 170 | 1 (0 init) | 2 | 1/2 | 0 | `LAYER_VIOLATION` |
| 77 | `analysis/memory` | [`src/monika/application/analysis/memory/background_review.py`](file:///D:/monika/src/monika/application/analysis/memory/background_review.py) | 169 | 1 (0 init) | 2 | 3/0 | 4 | `SECURITY/FINANCIAL_RISK \| LAYER_VIOLATION` |
| 78 | `analysis/memory` | [`src/monika/application/analysis/memory/background_review_fork.py`](file:///D:/monika/src/monika/application/analysis/memory/background_review_fork.py) | 161 | 0 (0 init) | 1 | 0/0 | 1 | `UNWIRED/ORPHAN \| DUPLICATE/SHIM` |
| 79 | `analysis/memory` | [`src/monika/application/analysis/memory/chronicle_curator.py`](file:///D:/monika/src/monika/application/analysis/memory/chronicle_curator.py) | 362 | 1 (0 init) | 1 | 2/2 | 3 | `SECURITY/FINANCIAL_RISK \| LAYER_VIOLATION` |
| 80 | `analysis/memory` | [`src/monika/application/analysis/memory/chronicle_writer.py`](file:///D:/monika/src/monika/application/analysis/memory/chronicle_writer.py) | 668 | 13 (0 init) | 7 | 2/8 | 10 | `LAYER_VIOLATION \| BLOCKING_ASYNC` |
| 81 | `analysis/memory` | [`src/monika/application/analysis/memory/context_engine.py`](file:///D:/monika/src/monika/application/analysis/memory/context_engine.py) | 99 | 0 (0 init) | 2 | 1/0 | 0 | `UNWIRED/ORPHAN \| DUPLICATE/SHIM \| LAYER_VIOLATION` |
| 82 | `analysis/memory` | [`src/monika/application/analysis/memory/counterfactual_simulator.py`](file:///D:/monika/src/monika/application/analysis/memory/counterfactual_simulator.py) | 454 | 2 (0 init) | 3 | 2/2 | 0 | `SECURITY/FINANCIAL_RISK \| LAYER_VIOLATION` |
| 83 | `analysis/memory` | [`src/monika/application/analysis/memory/decision_log.py`](file:///D:/monika/src/monika/application/analysis/memory/decision_log.py) | 216 | 8 (0 init) | 3 | 3/2 | 6 | `LAYER_VIOLATION` |
| 84 | `analysis/memory` | [`src/monika/application/analysis/memory/failure_taxonomy.py`](file:///D:/monika/src/monika/application/analysis/memory/failure_taxonomy.py) | 258 | 2 (0 init) | 2 | 0/0 | 0 | `HEALTHY` |
| 85 | `analysis/memory` | [`src/monika/application/analysis/memory/frozen_snapshot.py`](file:///D:/monika/src/monika/application/analysis/memory/frozen_snapshot.py) | 219 | 1 (0 init) | 1 | 0/1 | 4 | `LAYER_VIOLATION \| BLOCKING_ASYNC` |
| 86 | `analysis/memory` | [`src/monika/application/analysis/memory/layered_memory.py`](file:///D:/monika/src/monika/application/analysis/memory/layered_memory.py) | 542 | 7 (0 init) | 6 | 6/3 | 16 | `LAYER_VIOLATION \| BLOCKING_ASYNC` |
| 87 | `analysis/memory` | [`src/monika/application/analysis/memory/lesson_consolidator.py`](file:///D:/monika/src/monika/application/analysis/memory/lesson_consolidator.py) | 540 | 5 (0 init) | 9 | 8/4 | 1 | `SECURITY/FINANCIAL_RISK \| LAYER_VIOLATION \| BLOCKING_ASYNC` |
| 88 | `analysis/memory` | [`src/monika/application/analysis/memory/mechanical_anchor_index.py`](file:///D:/monika/src/monika/application/analysis/memory/mechanical_anchor_index.py) | 113 | 1 (0 init) | 2 | 0/0 | 0 | `TRANSITIVE_ORPHAN` |
| 89 | `analysis/memory` | [`src/monika/application/analysis/memory/memory_compressor.py`](file:///D:/monika/src/monika/application/analysis/memory/memory_compressor.py) | 172 | 1 (0 init) | 3 | 2/2 | 2 | `LAYER_VIOLATION` |
| 90 | `analysis/memory` | [`src/monika/application/analysis/memory/memory_lifecycle_gc.py`](file:///D:/monika/src/monika/application/analysis/memory/memory_lifecycle_gc.py) | 307 | 1 (0 init) | 3 | 1/1 | 1 | `LAYER_VIOLATION` |
| 91 | `analysis/memory` | [`src/monika/application/analysis/memory/negative_constraint_generator.py`](file:///D:/monika/src/monika/application/analysis/memory/negative_constraint_generator.py) | 146 | 3 (0 init) | 1 | 1/2 | 2 | `LAYER_VIOLATION` |
| 92 | `analysis/memory` | [`src/monika/application/analysis/memory/outcome_linker.py`](file:///D:/monika/src/monika/application/analysis/memory/outcome_linker.py) | 419 | 4 (0 init) | 4 | 4/3 | 8 | `LAYER_VIOLATION` |
| 93 | `analysis/memory` | [`src/monika/application/analysis/memory/playbook_ledger.py`](file:///D:/monika/src/monika/application/analysis/memory/playbook_ledger.py) | 261 | 6 (0 init) | 6 | 0/0 | 1 | `SECURITY/FINANCIAL_RISK` |
| 94 | `analysis/memory` | [`src/monika/application/analysis/memory/playbook_lifecycle.py`](file:///D:/monika/src/monika/application/analysis/memory/playbook_lifecycle.py) | 380 | 8 (0 init) | 6 | 0/0 | 3 | `SECURITY/FINANCIAL_RISK` |
| 95 | `analysis/memory` | [`src/monika/application/analysis/memory/playbook_linter.py`](file:///D:/monika/src/monika/application/analysis/memory/playbook_linter.py) | 173 | 2 (0 init) | 2 | 0/0 | 1 | `HEALTHY` |
| 96 | `analysis/memory` | [`src/monika/application/analysis/memory/progressive_loader.py`](file:///D:/monika/src/monika/application/analysis/memory/progressive_loader.py) | 154 | 2 (0 init) | 1 | 0/0 | 4 | `HEALTHY` |
| 97 | `analysis/memory` | [`src/monika/application/analysis/memory/prompt_cache_boundary.py`](file:///D:/monika/src/monika/application/analysis/memory/prompt_cache_boundary.py) | 163 | 0 (0 init) | 1 | 0/0 | 0 | `UNWIRED/ORPHAN \| DUPLICATE/SHIM` |
| 98 | `analysis/memory` | [`src/monika/application/analysis/memory/reflector.py`](file:///D:/monika/src/monika/application/analysis/memory/reflector.py) | 669 | 4 (0 init) | 11 | 18/3 | 15 | `SECURITY/FINANCIAL_RISK \| LAYER_VIOLATION` |
| 99 | `analysis/memory` | [`src/monika/application/analysis/memory/session_search.py`](file:///D:/monika/src/monika/application/analysis/memory/session_search.py) | 730 | 4 (0 init) | 5 | 7/8 | 14 | `SECURITY/FINANCIAL_RISK \| LAYER_VIOLATION` |
| 100 | `analysis/memory` | [`src/monika/application/analysis/memory/sharegpt_exporter.py`](file:///D:/monika/src/monika/application/analysis/memory/sharegpt_exporter.py) | 164 | 1 (0 init) | 1 | 0/0 | 1 | `HEALTHY` |
| 101 | `analysis/memory` | [`src/monika/application/analysis/memory/skill_ast_audit.py`](file:///D:/monika/src/monika/application/analysis/memory/skill_ast_audit.py) | 257 | 0 (0 init) | 2 | 0/0 | 0 | `UNWIRED/ORPHAN \| DUPLICATE/SHIM` |
| 102 | `analysis/memory` | [`src/monika/application/analysis/memory/skill_crystallizer.py`](file:///D:/monika/src/monika/application/analysis/memory/skill_crystallizer.py) | 709 | 5 (0 init) | 7 | 2/3 | 12 | `SECURITY/FINANCIAL_RISK \| LAYER_VIOLATION \| BLOCKING_ASYNC` |
| 103 | `analysis/memory` | [`src/monika/application/analysis/memory/skill_curator.py`](file:///D:/monika/src/monika/application/analysis/memory/skill_curator.py) | 329 | 1 (0 init) | 1 | 1/2 | 2 | `DUPLICATE/SHIM \| LAYER_VIOLATION` |
| 104 | `analysis/memory` | [`src/monika/application/analysis/memory/skill_evolution.py`](file:///D:/monika/src/monika/application/analysis/memory/skill_evolution.py) | 232 | 1 (0 init) | 2 | 1/2 | 1 | `DUPLICATE/SHIM \| LAYER_VIOLATION \| BLOCKING_ASYNC` |
| 105 | `analysis/memory` | [`src/monika/application/analysis/memory/skill_ledger_sha.py`](file:///D:/monika/src/monika/application/analysis/memory/skill_ledger_sha.py) | 173 | 0 (0 init) | 1 | 0/0 | 1 | `UNWIRED/ORPHAN \| DUPLICATE/SHIM` |
| 106 | `analysis/memory` | [`src/monika/application/analysis/memory/trajectory_compressor.py`](file:///D:/monika/src/monika/application/analysis/memory/trajectory_compressor.py) | 213 | 0 (0 init) | 3 | 0/0 | 1 | `UNWIRED/ORPHAN \| DUPLICATE/SHIM` |
| 107 | `analysis/memory` | [`src/monika/application/analysis/memory/working_scratchpad.py`](file:///D:/monika/src/monika/application/analysis/memory/working_scratchpad.py) | 136 | 5 (0 init) | 3 | 0/0 | 0 | `HEALTHY` |
| 108 | `analysis` | [`src/monika/application/analysis/pipeline_plugin.py`](file:///D:/monika/src/monika/application/analysis/pipeline_plugin.py) | 45 | 2 (0 init) | 1 | 0/1 | 0 | `LAYER_VIOLATION` |
| 109 | `analysis/prefetch` | [`src/monika/application/analysis/prefetch/__init__.py`](file:///D:/monika/src/monika/application/analysis/prefetch/__init__.py) | 0 | 28 (1 init) | 47 | 0/0 | 0 | `HEALTHY` |
| 110 | `analysis/prefetch` | [`src/monika/application/analysis/prefetch/digest_slice_generator.py`](file:///D:/monika/src/monika/application/analysis/prefetch/digest_slice_generator.py) | 439 | 3 (0 init) | 2 | 2/2 | 7 | `LAYER_VIOLATION` |
| 111 | `analysis/prefetch` | [`src/monika/application/analysis/prefetch/macro_preprocessor.py`](file:///D:/monika/src/monika/application/analysis/prefetch/macro_preprocessor.py) | 623 | 5 (0 init) | 6 | 3/4 | 6 | `LAYER_VIOLATION` |
| 112 | `analysis/prefetch` | [`src/monika/application/analysis/prefetch/news_digest/__init__.py`](file:///D:/monika/src/monika/application/analysis/prefetch/news_digest/__init__.py) | 85 | 15 (0 init) | 16 | 0/0 | 0 | `HEALTHY` |
| 113 | `analysis/prefetch` | [`src/monika/application/analysis/prefetch/news_digest/base.py`](file:///D:/monika/src/monika/application/analysis/prefetch/news_digest/base.py) | 98 | 6 (1 init) | 0 | 1/1 | 0 | `LAYER_VIOLATION` |
| 114 | `analysis/prefetch` | [`src/monika/application/analysis/prefetch/news_digest/classification.py`](file:///D:/monika/src/monika/application/analysis/prefetch/news_digest/classification.py) | 713 | 3 (1 init) | 3 | 5/6 | 11 | `SECURITY/FINANCIAL_RISK \| LAYER_VIOLATION` |
| 115 | `analysis/prefetch` | [`src/monika/application/analysis/prefetch/news_digest/constants.py`](file:///D:/monika/src/monika/application/analysis/prefetch/news_digest/constants.py) | 275 | 6 (1 init) | 0 | 0/0 | 0 | `HEALTHY` |
| 116 | `analysis/prefetch` | [`src/monika/application/analysis/prefetch/news_digest/generation.py`](file:///D:/monika/src/monika/application/analysis/prefetch/news_digest/generation.py) | 966 | 2 (1 init) | 1 | 11/6 | 11 | `SECURITY/FINANCIAL_RISK \| SMELL/GOD_FILE \| LAYER_VIOLATION` |
| 117 | `analysis/prefetch` | [`src/monika/application/analysis/prefetch/news_digest/helpers.py`](file:///D:/monika/src/monika/application/analysis/prefetch/news_digest/helpers.py) | 459 | 6 (1 init) | 0 | 2/0 | 1 | `LAYER_VIOLATION` |
| 118 | `analysis/prefetch` | [`src/monika/application/analysis/prefetch/news_digest/macro_context.py`](file:///D:/monika/src/monika/application/analysis/prefetch/news_digest/macro_context.py) | 495 | 3 (1 init) | 1 | 4/4 | 4 | `LAYER_VIOLATION` |
| 119 | `analysis/prefetch` | [`src/monika/application/analysis/prefetch/news_digest/processor.py`](file:///D:/monika/src/monika/application/analysis/prefetch/news_digest/processor.py) | 52 | 1 (1 init) | 3 | 1/0 | 0 | `LAYER_VIOLATION` |
| 120 | `analysis/prefetch` | [`src/monika/application/analysis/prefetch/news_digest/summaries.py`](file:///D:/monika/src/monika/application/analysis/prefetch/news_digest/summaries.py) | 170 | 2 (1 init) | 0 | 2/2 | 0 | `LAYER_VIOLATION` |
| 121 | `analysis/prefetch` | [`src/monika/application/analysis/prefetch/news_digest/verification.py`](file:///D:/monika/src/monika/application/analysis/prefetch/news_digest/verification.py) | 888 | 2 (1 init) | 2 | 7/6 | 6 | `SECURITY/FINANCIAL_RISK \| SMELL/GOD_FILE \| LAYER_VIOLATION` |
| 122 | `analysis/prefetch` | [`src/monika/application/analysis/prefetch/news_digest.py`](file:///D:/monika/src/monika/application/analysis/prefetch/news_digest.py) | 23 | 14 (1 init) | 16 | 0/0 | 0 | `SHADOWED/DEAD` |
| 123 | `analysis/prefetch` | [`src/monika/application/analysis/prefetch/pipeline.py`](file:///D:/monika/src/monika/application/analysis/prefetch/pipeline.py) | 61 | 2 (0 init) | 0 | 1/1 | 0 | `LAYER_VIOLATION` |
| 124 | `analysis/prefetch` | [`src/monika/application/analysis/prefetch/sentiment_aggregator.py`](file:///D:/monika/src/monika/application/analysis/prefetch/sentiment_aggregator.py) | 246 | 1 (0 init) | 1 | 0/0 | 1 | `HEALTHY` |
| 125 | `analysis/prefetch` | [`src/monika/application/analysis/prefetch/stage1_prefetcher.py`](file:///D:/monika/src/monika/application/analysis/prefetch/stage1_prefetcher.py) | 740 | 2 (0 init) | 11 | 9/2 | 14 | `LAYER_VIOLATION` |
| 126 | `analysis/prefetch` | [`src/monika/application/analysis/prefetch/stage2_prefetcher.py`](file:///D:/monika/src/monika/application/analysis/prefetch/stage2_prefetcher.py) | 1430 | 4 (0 init) | 14 | 9/3 | 33 | `SECURITY/FINANCIAL_RISK \| SMELL/GOD_FILE \| LAYER_VIOLATION` |
| 127 | `analysis/prompt` | [`src/monika/application/analysis/prompt/__init__.py`](file:///D:/monika/src/monika/application/analysis/prompt/__init__.py) | 50 | 48 (0 init) | 32 | 0/0 | 0 | `HEALTHY` |
| 128 | `analysis/prompt` | [`src/monika/application/analysis/prompt/prompt_assembler.py`](file:///D:/monika/src/monika/application/analysis/prompt/prompt_assembler.py) | 1270 | 5 (1 init) | 17 | 12/0 | 4 | `SMELL/GOD_FILE \| LAYER_VIOLATION` |
| 129 | `analysis/prompt` | [`src/monika/application/analysis/prompt/prompt_compiler.py`](file:///D:/monika/src/monika/application/analysis/prompt/prompt_compiler.py) | 950 | 41 (1 init) | 12 | 6/0 | 3 | `SMELL/GOD_FILE \| LAYER_VIOLATION` |
| 130 | `analysis/prompt` | [`src/monika/application/analysis/prompt/prompt_section_registry.py`](file:///D:/monika/src/monika/application/analysis/prompt/prompt_section_registry.py) | 243 | 3 (0 init) | 6 | 0/0 | 3 | `HEALTHY` |
| 131 | `analysis/prompt` | [`src/monika/application/analysis/prompt/risk_contract.py`](file:///D:/monika/src/monika/application/analysis/prompt/risk_contract.py) | 75 | 3 (1 init) | 1 | 0/0 | 0 | `SECURITY/FINANCIAL_RISK` |
| 132 | `analysis/recursive_harness` | [`src/monika/application/analysis/recursive_harness/__init__.py`](file:///D:/monika/src/monika/application/analysis/recursive_harness/__init__.py) | 82 | 14 (0 init) | 10 | 0/0 | 0 | `HEALTHY` |
| 133 | `analysis/recursive_harness` | [`src/monika/application/analysis/recursive_harness/composer.py`](file:///D:/monika/src/monika/application/analysis/recursive_harness/composer.py) | 78 | 1 (1 init) | 1 | 0/0 | 0 | `SECURITY/FINANCIAL_RISK` |
| 134 | `analysis/recursive_harness` | [`src/monika/application/analysis/recursive_harness/library.py`](file:///D:/monika/src/monika/application/analysis/recursive_harness/library.py) | 452 | 1 (1 init) | 4 | 6/0 | 5 | `LAYER_VIOLATION` |
| 135 | `analysis/recursive_harness` | [`src/monika/application/analysis/recursive_harness/prober.py`](file:///D:/monika/src/monika/application/analysis/recursive_harness/prober.py) | 436 | 2 (1 init) | 4 | 1/0 | 4 | `SECURITY/FINANCIAL_RISK \| LAYER_VIOLATION` |
| 136 | `analysis/recursive_harness` | [`src/monika/application/analysis/recursive_harness/proposer.py`](file:///D:/monika/src/monika/application/analysis/recursive_harness/proposer.py) | 128 | 2 (1 init) | 1 | 0/0 | 0 | `HEALTHY` |
| 137 | `analysis/recursive_harness` | [`src/monika/application/analysis/recursive_harness/selector.py`](file:///D:/monika/src/monika/application/analysis/recursive_harness/selector.py) | 148 | 2 (1 init) | 1 | 0/0 | 0 | `HEALTHY` |
| 138 | `analysis/recursive_harness` | [`src/monika/application/analysis/recursive_harness/service.py`](file:///D:/monika/src/monika/application/analysis/recursive_harness/service.py) | 243 | 6 (1 init) | 2 | 0/0 | 0 | `HEALTHY` |
| 139 | `analysis/recursive_harness` | [`src/monika/application/analysis/recursive_harness/surface.py`](file:///D:/monika/src/monika/application/analysis/recursive_harness/surface.py) | 146 | 6 (1 init) | 1 | 0/0 | 0 | `SECURITY/FINANCIAL_RISK` |
| 140 | `analysis/recursive_harness` | [`src/monika/application/analysis/recursive_harness/tree.py`](file:///D:/monika/src/monika/application/analysis/recursive_harness/tree.py) | 204 | 9 (1 init) | 7 | 0/0 | 0 | `HEALTHY` |
| 141 | `analysis/research` | [`src/monika/application/analysis/research/__init__.py`](file:///D:/monika/src/monika/application/analysis/research/__init__.py) | 7 | 0 (0 init) | 1 | 0/0 | 0 | `HEALTHY` |
| 142 | `analysis/research` | [`src/monika/application/analysis/research/macro_playbook_runner.py`](file:///D:/monika/src/monika/application/analysis/research/macro_playbook_runner.py) | 334 | 0 (1 init) | 1 | 3/2 | 4 | `UNWIRED/ORPHAN \| LAYER_VIOLATION` |
| 143 | `analysis` | [`src/monika/application/analysis/scenario_tree.py`](file:///D:/monika/src/monika/application/analysis/scenario_tree.py) | 301 | 1 (0 init) | 1 | 0/1 | 0 | `LAYER_VIOLATION` |
| 144 | `analysis/schemas` | [`src/monika/application/analysis/schemas/__init__.py`](file:///D:/monika/src/monika/application/analysis/schemas/__init__.py) | 54 | 13 (0 init) | 16 | 0/0 | 0 | `HEALTHY` |
| 145 | `analysis/schemas` | [`src/monika/application/analysis/schemas/analysis_schemas.py`](file:///D:/monika/src/monika/application/analysis/schemas/analysis_schemas.py) | 523 | 1 (0 init) | 3 | 0/0 | 0 | `SECURITY/FINANCIAL_RISK` |
| 146 | `analysis/schemas` | [`src/monika/application/analysis/schemas/brief_schemas.py`](file:///D:/monika/src/monika/application/analysis/schemas/brief_schemas.py) | 761 | 1 (0 init) | 1 | 0/0 | 5 | `SECURITY/FINANCIAL_RISK` |
| 147 | `analysis/schemas` | [`src/monika/application/analysis/schemas/common.py`](file:///D:/monika/src/monika/application/analysis/schemas/common.py) | 222 | 4 (0 init) | 0 | 0/0 | 0 | `HEALTHY` |
| 148 | `analysis/schemas` | [`src/monika/application/analysis/schemas/pydantic_schemas.py`](file:///D:/monika/src/monika/application/analysis/schemas/pydantic_schemas.py) | 72 | 2 (1 init) | 13 | 0/0 | 0 | `DUPLICATE/SHIM` |
| 149 | `analysis/schemas` | [`src/monika/application/analysis/schemas/schemas.py`](file:///D:/monika/src/monika/application/analysis/schemas/schemas.py) | 59 | 0 (0 init) | 0 | 0/0 | 0 | `DUPLICATE/SHIM` |
| 150 | `analysis/schemas` | [`src/monika/application/analysis/schemas/strict_schema.py`](file:///D:/monika/src/monika/application/analysis/schemas/strict_schema.py) | 147 | 1 (0 init) | 0 | 0/0 | 0 | `HEALTHY` |
| 151 | `analysis/schemas` | [`src/monika/application/analysis/schemas/sub_models.py`](file:///D:/monika/src/monika/application/analysis/schemas/sub_models.py) | 672 | 3 (0 init) | 2 | 0/0 | 0 | `HEALTHY` |
| 152 | `analysis/stages` | [`src/monika/application/analysis/stages/__init__.py`](file:///D:/monika/src/monika/application/analysis/stages/__init__.py) | 0 | 25 (2 init) | 43 | 0/0 | 0 | `HEALTHY` |
| 153 | `analysis/stages` | [`src/monika/application/analysis/stages/fundamental_debate.py`](file:///D:/monika/src/monika/application/analysis/stages/fundamental_debate.py) | 180 | 1 (0 init) | 0 | 0/1 | 4 | `LAYER_VIOLATION` |
| 154 | `analysis/stages` | [`src/monika/application/analysis/stages/fundamental_fallback.py`](file:///D:/monika/src/monika/application/analysis/stages/fundamental_fallback.py) | 349 | 1 (0 init) | 1 | 3/2 | 4 | `LAYER_VIOLATION` |
| 155 | `analysis/stages` | [`src/monika/application/analysis/stages/fundamental_stage.py`](file:///D:/monika/src/monika/application/analysis/stages/fundamental_stage.py) | 1478 | 8 (0 init) | 14 | 11/2 | 32 | `SECURITY/FINANCIAL_RISK \| SMELL/GOD_FILE \| LAYER_VIOLATION` |
| 156 | `analysis/stages` | [`src/monika/application/analysis/stages/fundamental_stage_recovery.py`](file:///D:/monika/src/monika/application/analysis/stages/fundamental_stage_recovery.py) | 189 | 0 (0 init) | 1 | 0/0 | 3 | `UNWIRED/ORPHAN` |
| 157 | `analysis/stages/per_asset` | [`src/monika/application/analysis/stages/per_asset/__init__.py`](file:///D:/monika/src/monika/application/analysis/stages/per_asset/__init__.py) | 40 | 12 (1 init) | 21 | 0/0 | 0 | `HEALTHY` |
| 158 | `analysis/stages/per_asset` | [`src/monika/application/analysis/stages/per_asset/context_builder.py`](file:///D:/monika/src/monika/application/analysis/stages/per_asset/context_builder.py) | 1435 | 5 (1 init) | 8 | 15/5 | 20 | `SECURITY/FINANCIAL_RISK \| SMELL/GOD_FILE \| LAYER_VIOLATION \| SYS_MODULES_HACK` |
| 159 | `analysis/stages/per_asset` | [`src/monika/application/analysis/stages/per_asset/runner.py`](file:///D:/monika/src/monika/application/analysis/stages/per_asset/runner.py) | 114 | 2 (1 init) | 3 | 1/0 | 2 | `LAYER_VIOLATION \| SYS_MODULES_HACK` |
| 160 | `analysis/stages/per_asset` | [`src/monika/application/analysis/stages/per_asset/runner_mixins/__init__.py`](file:///D:/monika/src/monika/application/analysis/stages/per_asset/runner_mixins/__init__.py) | 36 | 7 (0 init) | 8 | 0/0 | 0 | `HEALTHY` |
| 161 | `analysis/stages/per_asset` | [`src/monika/application/analysis/stages/per_asset/runner_mixins/base.py`](file:///D:/monika/src/monika/application/analysis/stages/per_asset/runner_mixins/base.py) | 168 | 6 (1 init) | 0 | 1/1 | 0 | `LAYER_VIOLATION \| SYS_MODULES_HACK` |
| 162 | `analysis/stages/per_asset` | [`src/monika/application/analysis/stages/per_asset/runner_mixins/batch_orchestrator.py`](file:///D:/monika/src/monika/application/analysis/stages/per_asset/runner_mixins/batch_orchestrator.py) | 212 | 0 (1 init) | 0 | 3/2 | 6 | `LAYER_VIOLATION` |
| 163 | `analysis/stages/per_asset` | [`src/monika/application/analysis/stages/per_asset/runner_mixins/post_verifications.py`](file:///D:/monika/src/monika/application/analysis/stages/per_asset/runner_mixins/post_verifications.py) | 532 | 0 (1 init) | 0 | 1/2 | 17 | `LAYER_VIOLATION` |
| 164 | `analysis/stages/per_asset` | [`src/monika/application/analysis/stages/per_asset/runner_mixins/prescreen.py`](file:///D:/monika/src/monika/application/analysis/stages/per_asset/runner_mixins/prescreen.py) | 501 | 0 (1 init) | 3 | 6/7 | 10 | `SECURITY/FINANCIAL_RISK \| LAYER_VIOLATION` |
| 165 | `analysis/stages/per_asset` | [`src/monika/application/analysis/stages/per_asset/runner_mixins/recovery.py`](file:///D:/monika/src/monika/application/analysis/stages/per_asset/runner_mixins/recovery.py) | 180 | 0 (1 init) | 1 | 1/2 | 3 | `LAYER_VIOLATION` |
| 166 | `analysis/stages/per_asset` | [`src/monika/application/analysis/stages/per_asset/runner_mixins/single_asset.py`](file:///D:/monika/src/monika/application/analysis/stages/per_asset/runner_mixins/single_asset.py) | 793 | 0 (1 init) | 3 | 4/2 | 14 | `SECURITY/FINANCIAL_RISK \| LAYER_VIOLATION` |
| 167 | `analysis/stages/per_asset` | [`src/monika/application/analysis/stages/per_asset/runner_mixins/single_asset_helpers.py`](file:///D:/monika/src/monika/application/analysis/stages/per_asset/runner_mixins/single_asset_helpers.py) | 613 | 1 (0 init) | 2 | 5/2 | 10 | `LAYER_VIOLATION \| SYS_MODULES_HACK` |
| 168 | `analysis/stages/per_asset` | [`src/monika/application/analysis/stages/per_asset/specialist_council.py`](file:///D:/monika/src/monika/application/analysis/stages/per_asset/specialist_council.py) | 589 | 3 (1 init) | 4 | 0/0 | 0 | `SECURITY/FINANCIAL_RISK` |
| 169 | `analysis/stages/per_asset` | [`src/monika/application/analysis/stages/per_asset/specialist_pipeline.py`](file:///D:/monika/src/monika/application/analysis/stages/per_asset/specialist_pipeline.py) | 956 | 2 (1 init) | 4 | 6/5 | 15 | `SECURITY/FINANCIAL_RISK \| SMELL/GOD_FILE \| LAYER_VIOLATION \| SYS_MODULES_HACK` |
| 170 | `analysis/stages/per_asset` | [`src/monika/application/analysis/stages/per_asset/verifiers.py`](file:///D:/monika/src/monika/application/analysis/stages/per_asset/verifiers.py) | 418 | 2 (1 init) | 0 | 8/7 | 3 | `SECURITY/FINANCIAL_RISK \| LAYER_VIOLATION \| SYS_MODULES_HACK` |
| 171 | `analysis/stages` | [`src/monika/application/analysis/stages/per_asset_stage.py`](file:///D:/monika/src/monika/application/analysis/stages/per_asset_stage.py) | 67 | 9 (0 init) | 14 | 0/1 | 0 | `DUPLICATE/SHIM \| LAYER_VIOLATION` |
| 172 | `analysis/stages` | [`src/monika/application/analysis/stages/preflight_gate.py`](file:///D:/monika/src/monika/application/analysis/stages/preflight_gate.py) | 285 | 2 (0 init) | 2 | 2/2 | 5 | `LAYER_VIOLATION` |
| 173 | `analysis/strategies` | [`src/monika/application/analysis/strategies/__init__.py`](file:///D:/monika/src/monika/application/analysis/strategies/__init__.py) | 145 | 73 (0 init) | 78 | 0/0 | 28 | `HEALTHY` |
| 174 | `analysis/strategies` | [`src/monika/application/analysis/strategies/asia_brk_metals.py`](file:///D:/monika/src/monika/application/analysis/strategies/asia_brk_metals.py) | 200 | 0 (1 init) | 1 | 0/1 | 0 | `REGISTRY_DYNAMIC \| LAYER_VIOLATION` |
| 175 | `analysis/strategies` | [`src/monika/application/analysis/strategies/asian_range_fade.py`](file:///D:/monika/src/monika/application/analysis/strategies/asian_range_fade.py) | 163 | 0 (1 init) | 1 | 0/0 | 0 | `REGISTRY_DYNAMIC` |
| 176 | `analysis/strategies` | [`src/monika/application/analysis/strategies/base_strategy.py`](file:///D:/monika/src/monika/application/analysis/strategies/base_strategy.py) | 449 | 60 (0 init) | 42 | 1/2 | 2 | `LAYER_VIOLATION` |
| 177 | `analysis/strategies` | [`src/monika/application/analysis/strategies/bb_volume_profile.py`](file:///D:/monika/src/monika/application/analysis/strategies/bb_volume_profile.py) | 141 | 0 (1 init) | 4 | 0/1 | 1 | `REGISTRY_DYNAMIC \| LAYER_VIOLATION` |
| 178 | `analysis/strategies` | [`src/monika/application/analysis/strategies/bollinger_reversion.py`](file:///D:/monika/src/monika/application/analysis/strategies/bollinger_reversion.py) | 181 | 0 (1 init) | 1 | 0/0 | 0 | `REGISTRY_DYNAMIC` |
| 179 | `analysis/strategies` | [`src/monika/application/analysis/strategies/btc_donchian_breakout.py`](file:///D:/monika/src/monika/application/analysis/strategies/btc_donchian_breakout.py) | 103 | 0 (1 init) | 2 | 1/1 | 0 | `SECURITY/FINANCIAL_RISK \| REGISTRY_DYNAMIC \| LAYER_VIOLATION` |
| 180 | `analysis/strategies` | [`src/monika/application/analysis/strategies/btc_us_momentum.py`](file:///D:/monika/src/monika/application/analysis/strategies/btc_us_momentum.py) | 186 | 0 (1 init) | 1 | 0/1 | 0 | `REGISTRY_DYNAMIC \| LAYER_VIOLATION` |
| 181 | `analysis/strategies` | [`src/monika/application/analysis/strategies/btcusd_dynamic_donchian.py`](file:///D:/monika/src/monika/application/analysis/strategies/btcusd_dynamic_donchian.py) | 197 | 0 (1 init) | 1 | 0/1 | 0 | `REGISTRY_DYNAMIC \| LAYER_VIOLATION` |
| 182 | `analysis/strategies` | [`src/monika/application/analysis/strategies/connors_rsi2_equity.py`](file:///D:/monika/src/monika/application/analysis/strategies/connors_rsi2_equity.py) | 309 | 1 (1 init) | 4 | 0/1 | 2 | `LAYER_VIOLATION` |
| 183 | `analysis/strategies` | [`src/monika/application/analysis/strategies/crude_london_breakout.py`](file:///D:/monika/src/monika/application/analysis/strategies/crude_london_breakout.py) | 200 | 0 (1 init) | 1 | 0/1 | 0 | `REGISTRY_DYNAMIC \| LAYER_VIOLATION` |
| 184 | `analysis/strategies` | [`src/monika/application/analysis/strategies/decay_monitor.py`](file:///D:/monika/src/monika/application/analysis/strategies/decay_monitor.py) | 373 | 10 (0 init) | 17 | 2/1 | 4 | `SECURITY/FINANCIAL_RISK \| LAYER_VIOLATION` |
| 185 | `analysis/strategies` | [`src/monika/application/analysis/strategies/evidence_store.py`](file:///D:/monika/src/monika/application/analysis/strategies/evidence_store.py) | 532 | 1 (0 init) | 10 | 0/0 | 3 | `SECURITY/FINANCIAL_RISK` |
| 186 | `analysis/strategies` | [`src/monika/application/analysis/strategies/gap_fade.py`](file:///D:/monika/src/monika/application/analysis/strategies/gap_fade.py) | 126 | 0 (1 init) | 3 | 0/0 | 0 | `REGISTRY_DYNAMIC` |
| 187 | `analysis/strategies` | [`src/monika/application/analysis/strategies/gbpusd_trend_breakout.py`](file:///D:/monika/src/monika/application/analysis/strategies/gbpusd_trend_breakout.py) | 165 | 0 (1 init) | 1 | 0/1 | 0 | `REGISTRY_DYNAMIC \| LAYER_VIOLATION` |
| 188 | `analysis/strategies` | [`src/monika/application/analysis/strategies/hypothesis_registry.py`](file:///D:/monika/src/monika/application/analysis/strategies/hypothesis_registry.py) | 296 | 1 (0 init) | 3 | 0/0 | 2 | `HEALTHY` |
| 189 | `analysis/strategies` | [`src/monika/application/analysis/strategies/liquidity_sweep_edge.py`](file:///D:/monika/src/monika/application/analysis/strategies/liquidity_sweep_edge.py) | 82 | 0 (1 init) | 7 | 0/0 | 0 | `SECURITY/FINANCIAL_RISK \| REGISTRY_DYNAMIC` |
| 190 | `analysis/strategies` | [`src/monika/application/analysis/strategies/london_gold_breakout.py`](file:///D:/monika/src/monika/application/analysis/strategies/london_gold_breakout.py) | 201 | 0 (1 init) | 2 | 0/1 | 0 | `SECURITY/FINANCIAL_RISK \| REGISTRY_DYNAMIC \| LAYER_VIOLATION` |
| 191 | `analysis/strategies` | [`src/monika/application/analysis/strategies/london_trend_breakout.py`](file:///D:/monika/src/monika/application/analysis/strategies/london_trend_breakout.py) | 199 | 0 (1 init) | 1 | 0/1 | 0 | `REGISTRY_DYNAMIC \| LAYER_VIOLATION` |
| 192 | `analysis/strategies` | [`src/monika/application/analysis/strategies/metals_donchian_trend.py`](file:///D:/monika/src/monika/application/analysis/strategies/metals_donchian_trend.py) | 176 | 0 (1 init) | 1 | 0/1 | 0 | `REGISTRY_DYNAMIC \| LAYER_VIOLATION` |
| 193 | `analysis/strategies` | [`src/monika/application/analysis/strategies/pretrade_gate.py`](file:///D:/monika/src/monika/application/analysis/strategies/pretrade_gate.py) | 273 | 3 (0 init) | 7 | 1/1 | 2 | `SECURITY/FINANCIAL_RISK \| LAYER_VIOLATION` |
| 194 | `analysis/strategies` | [`src/monika/application/analysis/strategies/registry.py`](file:///D:/monika/src/monika/application/analysis/strategies/registry.py) | 724 | 44 (1 init) | 29 | 1/2 | 17 | `SECURITY/FINANCIAL_RISK \| LAYER_VIOLATION \| BLOCKING_ASYNC` |
| 195 | `analysis/strategies` | [`src/monika/application/analysis/strategies/smc_fvg.py`](file:///D:/monika/src/monika/application/analysis/strategies/smc_fvg.py) | 167 | 0 (1 init) | 2 | 0/1 | 0 | `REGISTRY_DYNAMIC \| LAYER_VIOLATION` |
| 196 | `analysis/strategies` | [`src/monika/application/analysis/strategies/smt_divergence.py`](file:///D:/monika/src/monika/application/analysis/strategies/smt_divergence.py) | 178 | 0 (1 init) | 1 | 0/0 | 0 | `REGISTRY_DYNAMIC` |
| 197 | `analysis/strategies` | [`src/monika/application/analysis/strategies/strategy_plugin.py`](file:///D:/monika/src/monika/application/analysis/strategies/strategy_plugin.py) | 64 | 0 (0 init) | 1 | 0/0 | 0 | `UNWIRED/ORPHAN` |
| 198 | `analysis/strategies` | [`src/monika/application/analysis/strategies/synthesized/__init__.py`](file:///D:/monika/src/monika/application/analysis/strategies/synthesized/__init__.py) | 1 | 0 (0 init) | 3 | 0/0 | 0 | `HEALTHY` |
| 199 | `analysis/strategies` | [`src/monika/application/analysis/strategies/synthesized/alpha_audusd_5f9ce8.py`](file:///D:/monika/src/monika/application/analysis/strategies/synthesized/alpha_audusd_5f9ce8.py) | 207 | 0 (0 init) | 0 | 0/1 | 0 | `DB_DYNAMIC_SYNTH/LOOKAHEAD \| LAYER_VIOLATION` |
| 200 | `analysis/strategies` | [`src/monika/application/analysis/strategies/synthesized/alpha_btcusd_96feb9.py`](file:///D:/monika/src/monika/application/analysis/strategies/synthesized/alpha_btcusd_96feb9.py) | 219 | 0 (0 init) | 0 | 0/1 | 1 | `DB_DYNAMIC_SYNTH/LOOKAHEAD \| LAYER_VIOLATION` |
| 201 | `analysis/strategies` | [`src/monika/application/analysis/strategies/synthesized/alpha_btcusd_b22661.py`](file:///D:/monika/src/monika/application/analysis/strategies/synthesized/alpha_btcusd_b22661.py) | 174 | 0 (0 init) | 0 | 0/1 | 0 | `DB_DYNAMIC_SYNTH/LOOKAHEAD \| LAYER_VIOLATION` |
| 202 | `analysis/strategies` | [`src/monika/application/analysis/strategies/synthesized/alpha_eurusd_6d622a.py`](file:///D:/monika/src/monika/application/analysis/strategies/synthesized/alpha_eurusd_6d622a.py) | 206 | 0 (0 init) | 2 | 0/1 | 5 | `DB_DYNAMIC_SYNTH/LOOKAHEAD \| LAYER_VIOLATION` |
| 203 | `analysis/strategies` | [`src/monika/application/analysis/strategies/synthesized/alpha_eurusd_8060ed.py`](file:///D:/monika/src/monika/application/analysis/strategies/synthesized/alpha_eurusd_8060ed.py) | 120 | 0 (0 init) | 1 | 0/1 | 1 | `QUARANTINED/DEAD \| LAYER_VIOLATION` |
| 204 | `analysis/strategies` | [`src/monika/application/analysis/strategies/synthesized/alpha_gbpusd_867953.py`](file:///D:/monika/src/monika/application/analysis/strategies/synthesized/alpha_gbpusd_867953.py) | 173 | 0 (0 init) | 1 | 0/1 | 1 | `DB_DYNAMIC_SYNTH/LOOKAHEAD \| LAYER_VIOLATION` |
| 205 | `analysis/strategies` | [`src/monika/application/analysis/strategies/synthesized/alpha_usdjpy_13a603.py`](file:///D:/monika/src/monika/application/analysis/strategies/synthesized/alpha_usdjpy_13a603.py) | 276 | 0 (0 init) | 2 | 0/1 | 1 | `DB_DYNAMIC_SYNTH/LOOKAHEAD \| LAYER_VIOLATION` |
| 206 | `analysis/strategies` | [`src/monika/application/analysis/strategies/synthesized/alpha_usdjpy_7c9264.py`](file:///D:/monika/src/monika/application/analysis/strategies/synthesized/alpha_usdjpy_7c9264.py) | 165 | 0 (0 init) | 0 | 0/1 | 1 | `SECURITY/FINANCIAL_RISK \| DB_DYNAMIC_SYNTH/LOOKAHEAD \| LAYER_VIOLATION` |
| 207 | `analysis/strategies` | [`src/monika/application/analysis/strategies/synthesized/alpha_usdjpy_e3c1b2.py`](file:///D:/monika/src/monika/application/analysis/strategies/synthesized/alpha_usdjpy_e3c1b2.py) | 167 | 0 (0 init) | 0 | 0/1 | 1 | `DB_DYNAMIC_SYNTH/LOOKAHEAD \| LAYER_VIOLATION` |
| 208 | `analysis/strategies` | [`src/monika/application/analysis/strategies/synthesized/alpha_xauusd_5044bf.py`](file:///D:/monika/src/monika/application/analysis/strategies/synthesized/alpha_xauusd_5044bf.py) | 156 | 0 (0 init) | 1 | 0/1 | 0 | `QUARANTINED/DEAD \| LAYER_VIOLATION` |
| 209 | `analysis/strategies` | [`src/monika/application/analysis/strategies/synthesized/alpha_xauusd_7358c1.py`](file:///D:/monika/src/monika/application/analysis/strategies/synthesized/alpha_xauusd_7358c1.py) | 199 | 0 (0 init) | 0 | 0/1 | 1 | `QUARANTINED/DEAD \| LAYER_VIOLATION` |
| 210 | `analysis/strategies` | [`src/monika/application/analysis/strategies/synthesized/alpha_xauusd_78210e.py`](file:///D:/monika/src/monika/application/analysis/strategies/synthesized/alpha_xauusd_78210e.py) | 131 | 0 (0 init) | 0 | 0/1 | 1 | `DB_DYNAMIC_SYNTH/LOOKAHEAD \| LAYER_VIOLATION` |
| 211 | `analysis/strategies` | [`src/monika/application/analysis/strategies/synthesized/alpha_xauusd_94ad53.py`](file:///D:/monika/src/monika/application/analysis/strategies/synthesized/alpha_xauusd_94ad53.py) | 255 | 0 (0 init) | 1 | 0/1 | 2 | `DB_DYNAMIC_SYNTH/LOOKAHEAD \| LAYER_VIOLATION` |
| 212 | `analysis/strategies` | [`src/monika/application/analysis/strategies/synthesized/alpha_xauusd_96d26b.py`](file:///D:/monika/src/monika/application/analysis/strategies/synthesized/alpha_xauusd_96d26b.py) | 172 | 0 (0 init) | 1 | 0/1 | 0 | `DB_DYNAMIC_SYNTH/LOOKAHEAD \| LAYER_VIOLATION` |
| 213 | `analysis/strategies` | [`src/monika/application/analysis/strategies/synthesized/alpha_xauusd_a6d004.py`](file:///D:/monika/src/monika/application/analysis/strategies/synthesized/alpha_xauusd_a6d004.py) | 152 | 0 (0 init) | 0 | 0/1 | 1 | `DB_DYNAMIC_SYNTH/LOOKAHEAD \| LAYER_VIOLATION` |
| 214 | `analysis/strategies` | [`src/monika/application/analysis/strategies/synthesized/alpha_xauusd_a84e8d.py`](file:///D:/monika/src/monika/application/analysis/strategies/synthesized/alpha_xauusd_a84e8d.py) | 184 | 0 (0 init) | 0 | 0/1 | 0 | `QUARANTINED/DEAD \| LAYER_VIOLATION` |
| 215 | `analysis/strategies` | [`src/monika/application/analysis/strategies/synthesized/alpha_xbrusd_e55dbf.py`](file:///D:/monika/src/monika/application/analysis/strategies/synthesized/alpha_xbrusd_e55dbf.py) | 211 | 0 (0 init) | 1 | 0/1 | 1 | `SECURITY/FINANCIAL_RISK \| DB_DYNAMIC_SYNTH/LOOKAHEAD \| LAYER_VIOLATION` |
| 216 | `analysis/strategies` | [`src/monika/application/analysis/strategies/synthesized/alpha_xtiusd_374fa7.py`](file:///D:/monika/src/monika/application/analysis/strategies/synthesized/alpha_xtiusd_374fa7.py) | 172 | 0 (0 init) | 0 | 0/1 | 1 | `QUARANTINED/DEAD \| LAYER_VIOLATION` |
| 217 | `analysis/strategies` | [`src/monika/application/analysis/strategies/synthesized/alpha_xtiusd_83031c.py`](file:///D:/monika/src/monika/application/analysis/strategies/synthesized/alpha_xtiusd_83031c.py) | 190 | 0 (0 init) | 1 | 0/1 | 1 | `QUARANTINED/DEAD \| LAYER_VIOLATION` |
| 218 | `analysis/strategies` | [`src/monika/application/analysis/strategies/synthesized/alpha_xtiusd_f30ff5.py`](file:///D:/monika/src/monika/application/analysis/strategies/synthesized/alpha_xtiusd_f30ff5.py) | 180 | 0 (0 init) | 1 | 0/1 | 2 | `DB_DYNAMIC_SYNTH/LOOKAHEAD \| LAYER_VIOLATION` |
| 219 | `analysis/strategies` | [`src/monika/application/analysis/strategies/synthesized/alpha_xtiusd_fd5506.py`](file:///D:/monika/src/monika/application/analysis/strategies/synthesized/alpha_xtiusd_fd5506.py) | 203 | 0 (0 init) | 0 | 0/1 | 1 | `DB_DYNAMIC_SYNTH/LOOKAHEAD \| LAYER_VIOLATION` |
| 220 | `analysis/strategies` | [`src/monika/application/analysis/strategies/tokyo_range_fade.py`](file:///D:/monika/src/monika/application/analysis/strategies/tokyo_range_fade.py) | 200 | 0 (1 init) | 0 | 0/0 | 0 | `REGISTRY_DYNAMIC` |
| 221 | `analysis/strategies` | [`src/monika/application/analysis/strategies/tokyo_sweep.py`](file:///D:/monika/src/monika/application/analysis/strategies/tokyo_sweep.py) | 169 | 0 (1 init) | 2 | 0/0 | 0 | `REGISTRY_DYNAMIC` |
| 222 | `analysis/strategies` | [`src/monika/application/analysis/strategies/tri_convergent_alpha.py`](file:///D:/monika/src/monika/application/analysis/strategies/tri_convergent_alpha.py) | 277 | 0 (1 init) | 3 | 1/1 | 1 | `SECURITY/FINANCIAL_RISK \| REGISTRY_DYNAMIC \| LAYER_VIOLATION` |
| 223 | `analysis/strategies` | [`src/monika/application/analysis/strategies/tsm_momentum.py`](file:///D:/monika/src/monika/application/analysis/strategies/tsm_momentum.py) | 203 | 0 (1 init) | 5 | 2/1 | 1 | `SECURITY/FINANCIAL_RISK \| REGISTRY_DYNAMIC \| LAYER_VIOLATION` |
| 224 | `analysis/strategies` | [`src/monika/application/analysis/strategies/usdjpy_atr_exhaustion.py`](file:///D:/monika/src/monika/application/analysis/strategies/usdjpy_atr_exhaustion.py) | 193 | 0 (1 init) | 1 | 0/1 | 1 | `REGISTRY_DYNAMIC \| LAYER_VIOLATION` |
| 225 | `analysis/strategies` | [`src/monika/application/analysis/strategies/vwap_reversion.py`](file:///D:/monika/src/monika/application/analysis/strategies/vwap_reversion.py) | 160 | 0 (1 init) | 2 | 0/0 | 0 | `REGISTRY_DYNAMIC` |
| 226 | `analysis/strategies` | [`src/monika/application/analysis/strategies/xau_trend_engine.py`](file:///D:/monika/src/monika/application/analysis/strategies/xau_trend_engine.py) | 183 | 0 (1 init) | 2 | 1/1 | 0 | `SECURITY/FINANCIAL_RISK \| REGISTRY_DYNAMIC \| LAYER_VIOLATION` |
| 227 | `analysis/strategies` | [`src/monika/application/analysis/strategies/xauusd_atr_exhaustion.py`](file:///D:/monika/src/monika/application/analysis/strategies/xauusd_atr_exhaustion.py) | 172 | 0 (1 init) | 1 | 0/1 | 0 | `REGISTRY_DYNAMIC \| LAYER_VIOLATION` |
| 228 | `analysis/strategies` | [`src/monika/application/analysis/strategies/xti_pairs_readiness.py`](file:///D:/monika/src/monika/application/analysis/strategies/xti_pairs_readiness.py) | 268 | 0 (1 init) | 1 | 2/1 | 2 | `SECURITY/FINANCIAL_RISK \| REGISTRY_DYNAMIC \| LAYER_VIOLATION` |
| 229 | `analysis/strategies` | [`src/monika/application/analysis/strategies/xtiusd_atr_exhaustion.py`](file:///D:/monika/src/monika/application/analysis/strategies/xtiusd_atr_exhaustion.py) | 187 | 0 (1 init) | 1 | 0/1 | 1 | `REGISTRY_DYNAMIC \| LAYER_VIOLATION` |
| 230 | `analysis/subagent` | [`src/monika/application/analysis/subagent/__init__.py`](file:///D:/monika/src/monika/application/analysis/subagent/__init__.py) | 5 | 5 (0 init) | 7 | 0/0 | 0 | `HEALTHY` |
| 231 | `analysis/subagent` | [`src/monika/application/analysis/subagent/adhoc_manager.py`](file:///D:/monika/src/monika/application/analysis/subagent/adhoc_manager.py) | 193 | 1 (0 init) | 1 | 1/0 | 2 | `SECURITY/FINANCIAL_RISK \| LAYER_VIOLATION` |
| 232 | `analysis/subagent` | [`src/monika/application/analysis/subagent/isolated_harness.py`](file:///D:/monika/src/monika/application/analysis/subagent/isolated_harness.py) | 422 | 4 (1 init) | 6 | 0/0 | 5 | `HEALTHY` |
| 233 | `analysis` | [`src/monika/application/analysis/subagent_blackboard.py`](file:///D:/monika/src/monika/application/analysis/subagent_blackboard.py) | 122 | 1 (0 init) | 2 | 1/0 | 0 | `LAYER_VIOLATION` |
| 234 | `analysis` | [`src/monika/application/analysis/subagent_spawner.py`](file:///D:/monika/src/monika/application/analysis/subagent_spawner.py) | 1364 | 3 (0 init) | 19 | 4/0 | 6 | `SECURITY/FINANCIAL_RISK \| SMELL/GOD_FILE \| LAYER_VIOLATION` |
| 235 | `analysis/validators` | [`src/monika/application/analysis/validators/__init__.py`](file:///D:/monika/src/monika/application/analysis/validators/__init__.py) | 0 | 10 (0 init) | 52 | 0/0 | 0 | `HEALTHY` |
| 236 | `analysis/validators` | [`src/monika/application/analysis/validators/adjudication_verifier.py`](file:///D:/monika/src/monika/application/analysis/validators/adjudication_verifier.py) | 274 | 1 (0 init) | 10 | 1/0 | 1 | `LAYER_VIOLATION` |
| 237 | `analysis/validators` | [`src/monika/application/analysis/validators/adversarial_check.py`](file:///D:/monika/src/monika/application/analysis/validators/adversarial_check.py) | 392 | 1 (0 init) | 14 | 6/2 | 6 | `LAYER_VIOLATION` |
| 238 | `analysis/validators` | [`src/monika/application/analysis/validators/confluence_verifier.py`](file:///D:/monika/src/monika/application/analysis/validators/confluence_verifier.py) | 100 | 2 (0 init) | 4 | 1/1 | 3 | `SECURITY/FINANCIAL_RISK \| LAYER_VIOLATION` |
| 239 | `analysis/validators` | [`src/monika/application/analysis/validators/core_data_validator.py`](file:///D:/monika/src/monika/application/analysis/validators/core_data_validator.py) | 259 | 1 (0 init) | 5 | 3/2 | 1 | `LAYER_VIOLATION` |
| 240 | `analysis/validators` | [`src/monika/application/analysis/validators/cross_timeframe_gate.py`](file:///D:/monika/src/monika/application/analysis/validators/cross_timeframe_gate.py) | 244 | 1 (0 init) | 1 | 0/0 | 0 | `HEALTHY` |
| 241 | `analysis/validators` | [`src/monika/application/analysis/validators/float_coercion.py`](file:///D:/monika/src/monika/application/analysis/validators/float_coercion.py) | 66 | 0 (0 init) | 1 | 0/0 | 0 | `UNWIRED/ORPHAN \| DUPLICATE/SHIM` |
| 242 | `analysis/validators` | [`src/monika/application/analysis/validators/fundamental_verifier.py`](file:///D:/monika/src/monika/application/analysis/validators/fundamental_verifier.py) | 142 | 2 (0 init) | 2 | 2/1 | 1 | `LAYER_VIOLATION` |
| 243 | `analysis/validators` | [`src/monika/application/analysis/validators/in_harness_grounding.py`](file:///D:/monika/src/monika/application/analysis/validators/in_harness_grounding.py) | 375 | 2 (0 init) | 8 | 0/0 | 2 | `HEALTHY` |
| 244 | `analysis/validators` | [`src/monika/application/analysis/validators/market_snapshot.py`](file:///D:/monika/src/monika/application/analysis/validators/market_snapshot.py) | 269 | 2 (0 init) | 4 | 1/2 | 3 | `LAYER_VIOLATION` |
| 245 | `analysis/validators` | [`src/monika/application/analysis/validators/output_verifier.py`](file:///D:/monika/src/monika/application/analysis/validators/output_verifier.py) | 671 | 1 (0 init) | 7 | 2/0 | 4 | `SECURITY/FINANCIAL_RISK \| LAYER_VIOLATION` |
| 246 | `analysis/validators` | [`src/monika/application/analysis/validators/precommit_gate.py`](file:///D:/monika/src/monika/application/analysis/validators/precommit_gate.py) | 235 | 1 (0 init) | 6 | 1/2 | 7 | `SECURITY/FINANCIAL_RISK \| LAYER_VIOLATION` |
| 247 | `backtest` | [`src/monika/application/backtest/__init__.py`](file:///D:/monika/src/monika/application/backtest/__init__.py) | 17 | 16 (1 init) | 58 | 0/0 | 0 | `HEALTHY` |
| 248 | `backtest` | [`src/monika/application/backtest/alpha_validation.py`](file:///D:/monika/src/monika/application/backtest/alpha_validation.py) | 242 | 2 (0 init) | 3 | 0/0 | 0 | `SECURITY/FINANCIAL_RISK` |
| 249 | `backtest` | [`src/monika/application/backtest/batch_scenario_runner.py`](file:///D:/monika/src/monika/application/backtest/batch_scenario_runner.py) | 175 | 1 (0 init) | 1 | 0/0 | 2 | `SECURITY/FINANCIAL_RISK` |
| 250 | `backtest` | [`src/monika/application/backtest/benchmark_tracker.py`](file:///D:/monika/src/monika/application/backtest/benchmark_tracker.py) | 109 | 0 (1 init) | 1 | 0/0 | 0 | `UNWIRED/ORPHAN` |
| 251 | `backtest` | [`src/monika/application/backtest/decision_memory.py`](file:///D:/monika/src/monika/application/backtest/decision_memory.py) | 105 | 0 (0 init) | 1 | 3/1 | 0 | `UNWIRED/ORPHAN \| LAYER_VIOLATION` |
| 252 | `backtest/engines` | [`src/monika/application/backtest/engines/__init__.py`](file:///D:/monika/src/monika/application/backtest/engines/__init__.py) | 20 | 0 (0 init) | 1 | 0/0 | 0 | `HEALTHY` |
| 253 | `backtest/engines` | [`src/monika/application/backtest/engines/crypto_engine.py`](file:///D:/monika/src/monika/application/backtest/engines/crypto_engine.py) | 74 | 0 (1 init) | 1 | 0/0 | 0 | `UNWIRED/ORPHAN` |
| 254 | `backtest/engines` | [`src/monika/application/backtest/engines/equity_engine.py`](file:///D:/monika/src/monika/application/backtest/engines/equity_engine.py) | 71 | 0 (1 init) | 1 | 0/0 | 0 | `UNWIRED/ORPHAN` |
| 255 | `backtest/engines` | [`src/monika/application/backtest/engines/forex_engine.py`](file:///D:/monika/src/monika/application/backtest/engines/forex_engine.py) | 93 | 0 (1 init) | 1 | 0/0 | 0 | `UNWIRED/ORPHAN` |
| 256 | `backtest/engines` | [`src/monika/application/backtest/engines/futures_engine.py`](file:///D:/monika/src/monika/application/backtest/engines/futures_engine.py) | 96 | 0 (1 init) | 1 | 0/0 | 0 | `UNWIRED/ORPHAN` |
| 257 | `backtest` | [`src/monika/application/backtest/isolated_strategy_harness.py`](file:///D:/monika/src/monika/application/backtest/isolated_strategy_harness.py) | 1651 | 3 (0 init) | 7 | 1/2 | 8 | `SECURITY/FINANCIAL_RISK \| SMELL/GOD_FILE \| LAYER_VIOLATION` |
| 258 | `backtest` | [`src/monika/application/backtest/matrix_alignment.py`](file:///D:/monika/src/monika/application/backtest/matrix_alignment.py) | 189 | 0 (0 init) | 1 | 1/2 | 0 | `UNWIRED/ORPHAN \| LAYER_VIOLATION` |
| 259 | `backtest` | [`src/monika/application/backtest/monte_carlo_engine.py`](file:///D:/monika/src/monika/application/backtest/monte_carlo_engine.py) | 158 | 2 (0 init) | 7 | 0/0 | 0 | `HEALTHY` |
| 260 | `backtest` | [`src/monika/application/backtest/offline_signal_engine.py`](file:///D:/monika/src/monika/application/backtest/offline_signal_engine.py) | 157 | 0 (0 init) | 2 | 0/0 | 0 | `UNWIRED/ORPHAN` |
| 261 | `backtest` | [`src/monika/application/backtest/outcome_evaluator.py`](file:///D:/monika/src/monika/application/backtest/outcome_evaluator.py) | 780 | 5 (1 init) | 15 | 4/2 | 2 | `SECURITY/FINANCIAL_RISK \| LAYER_VIOLATION` |
| 262 | `backtest` | [`src/monika/application/backtest/performance_metrics.py`](file:///D:/monika/src/monika/application/backtest/performance_metrics.py) | 139 | 2 (0 init) | 2 | 0/0 | 0 | `HEALTHY` |
| 263 | `backtest` | [`src/monika/application/backtest/point_in_time_engine.py`](file:///D:/monika/src/monika/application/backtest/point_in_time_engine.py) | 1454 | 5 (1 init) | 15 | 4/2 | 20 | `SECURITY/FINANCIAL_RISK \| SMELL/GOD_FILE \| LAYER_VIOLATION` |
| 264 | `backtest` | [`src/monika/application/backtest/price_series.py`](file:///D:/monika/src/monika/application/backtest/price_series.py) | 224 | 0 (0 init) | 2 | 1/2 | 0 | `UNWIRED/ORPHAN \| LAYER_VIOLATION` |
| 265 | `backtest` | [`src/monika/application/backtest/report_generator.py`](file:///D:/monika/src/monika/application/backtest/report_generator.py) | 379 | 2 (1 init) | 6 | 1/0 | 2 | `SECURITY/FINANCIAL_RISK \| LAYER_VIOLATION` |
| 266 | `backtest` | [`src/monika/application/backtest/run_card.py`](file:///D:/monika/src/monika/application/backtest/run_card.py) | 205 | 0 (0 init) | 1 | 0/0 | 1 | `UNWIRED/ORPHAN \| DUPLICATE/SHIM` |
| 267 | `backtest` | [`src/monika/application/backtest/statistical_tests.py`](file:///D:/monika/src/monika/application/backtest/statistical_tests.py) | 308 | 3 (0 init) | 4 | 0/0 | 0 | `HEALTHY` |
| 268 | `backtest` | [`src/monika/application/backtest/time_machine.py`](file:///D:/monika/src/monika/application/backtest/time_machine.py) | 56 | 0 (0 init) | 1 | 0/0 | 0 | `UNWIRED/ORPHAN` |
| 269 | `backtest` | [`src/monika/application/backtest/walk_forward_engine.py`](file:///D:/monika/src/monika/application/backtest/walk_forward_engine.py) | 401 | 5 (1 init) | 9 | 2/0 | 0 | `SECURITY/FINANCIAL_RISK \| LAYER_VIOLATION` |
| 270 | `benchmark` | [`src/monika/application/benchmark/__init__.py`](file:///D:/monika/src/monika/application/benchmark/__init__.py) | 0 | 31 (1 init) | 27 | 0/0 | 0 | `HEALTHY` |
| 271 | `benchmark` | [`src/monika/application/benchmark/alpha_arena.py`](file:///D:/monika/src/monika/application/benchmark/alpha_arena.py) | 204 | 3 (0 init) | 2 | 2/1 | 2 | `LAYER_VIOLATION \| BLOCKING_ASYNC` |
| 272 | `benchmark` | [`src/monika/application/benchmark/benchmark_scorer.py`](file:///D:/monika/src/monika/application/benchmark/benchmark_scorer.py) | 470 | 0 (0 init) | 0 | 0/0 | 0 | `DUPLICATE/SHIM` |
| 273 | `benchmark` | [`src/monika/application/benchmark/config.py`](file:///D:/monika/src/monika/application/benchmark/config.py) | 26 | 1 (0 init) | 0 | 0/0 | 0 | `HEALTHY` |
| 274 | `benchmark` | [`src/monika/application/benchmark/db_access.py`](file:///D:/monika/src/monika/application/benchmark/db_access.py) | 752 | 8 (0 init) | 1 | 1/2 | 1 | `SECURITY/FINANCIAL_RISK \| LAYER_VIOLATION` |
| 275 | `benchmark` | [`src/monika/application/benchmark/db_models.py`](file:///D:/monika/src/monika/application/benchmark/db_models.py) | 21 | 6 (0 init) | 2 | 2/0 | 0 | `DUPLICATE/SHIM \| LAYER_VIOLATION` |
| 276 | `benchmark` | [`src/monika/application/benchmark/deterministic.py`](file:///D:/monika/src/monika/application/benchmark/deterministic.py) | 111 | 2 (0 init) | 1 | 0/0 | 0 | `HEALTHY` |
| 277 | `benchmark` | [`src/monika/application/benchmark/fixture_loader.py`](file:///D:/monika/src/monika/application/benchmark/fixture_loader.py) | 779 | 10 (0 init) | 1 | 0/0 | 3 | `HEALTHY` |
| 278 | `benchmark` | [`src/monika/application/benchmark/invoker.py`](file:///D:/monika/src/monika/application/benchmark/invoker.py) | 444 | 3 (0 init) | 2 | 3/0 | 8 | `LAYER_VIOLATION` |
| 279 | `benchmark` | [`src/monika/application/benchmark/judge.py`](file:///D:/monika/src/monika/application/benchmark/judge.py) | 286 | 1 (0 init) | 7 | 0/0 | 1 | `HEALTHY` |
| 280 | `benchmark` | [`src/monika/application/benchmark/model_registry.py`](file:///D:/monika/src/monika/application/benchmark/model_registry.py) | 194 | 4 (0 init) | 3 | 0/0 | 0 | `DUPLICATE/SHIM` |
| 281 | `benchmark` | [`src/monika/application/benchmark/paired_evaluator.py`](file:///D:/monika/src/monika/application/benchmark/paired_evaluator.py) | 312 | 1 (0 init) | 1 | 0/0 | 0 | `HEALTHY` |
| 282 | `benchmark` | [`src/monika/application/benchmark/pricing.py`](file:///D:/monika/src/monika/application/benchmark/pricing.py) | 24 | 1 (0 init) | 1 | 0/0 | 0 | `DUPLICATE/SHIM` |
| 283 | `benchmark` | [`src/monika/application/benchmark/prompt_evolution.py`](file:///D:/monika/src/monika/application/benchmark/prompt_evolution.py) | 599 | 1 (0 init) | 8 | 4/0 | 6 | `LAYER_VIOLATION \| BLOCKING_ASYNC` |
| 284 | `benchmark` | [`src/monika/application/benchmark/report.py`](file:///D:/monika/src/monika/application/benchmark/report.py) | 62 | 3 (0 init) | 0 | 1/1 | 0 | `LAYER_VIOLATION` |
| 285 | `benchmark` | [`src/monika/application/benchmark/run_benchmark.py`](file:///D:/monika/src/monika/application/benchmark/run_benchmark.py) | 203 | 0 (0 init) | 0 | 1/1 | 1 | `SECURITY/FINANCIAL_RISK \| LAYER_VIOLATION \| BLOCKING_ASYNC` |
| 286 | `benchmark` | [`src/monika/application/benchmark/runner.py`](file:///D:/monika/src/monika/application/benchmark/runner.py) | 489 | 3 (0 init) | 1 | 2/1 | 10 | `SECURITY/FINANCIAL_RISK \| LAYER_VIOLATION` |
| 287 | `benchmark` | [`src/monika/application/benchmark/decision_model_scorer.py`](file:///D:/monika/src/monika/application/benchmark/decision_model_scorer.py) | 190 | 1 (0 init) | 1 | 0/0 | 0 | `HEALTHY` |
| 288 | `benchmark/task_specs` | [`src/monika/application/benchmark/task_specs/__init__.py`](file:///D:/monika/src/monika/application/benchmark/task_specs/__init__.py) | 205 | 14 (0 init) | 2 | 0/0 | 0 | `HEALTHY` |
| 289 | `benchmark/task_specs` | [`src/monika/application/benchmark/task_specs/base.py`](file:///D:/monika/src/monika/application/benchmark/task_specs/base.py) | 90 | 10 (1 init) | 0 | 0/1 | 0 | `LAYER_VIOLATION` |
| 290 | `benchmark/task_specs` | [`src/monika/application/benchmark/task_specs/chat_cases.py`](file:///D:/monika/src/monika/application/benchmark/task_specs/chat_cases.py) | 256 | 2 (1 init) | 0 | 0/0 | 1 | `HEALTHY` |
| 291 | `benchmark/task_specs` | [`src/monika/application/benchmark/task_specs/debate_cases.py`](file:///D:/monika/src/monika/application/benchmark/task_specs/debate_cases.py) | 324 | 2 (1 init) | 0 | 0/0 | 4 | `HEALTHY` |
| 292 | `benchmark/task_specs` | [`src/monika/application/benchmark/task_specs/macro_cases.py`](file:///D:/monika/src/monika/application/benchmark/task_specs/macro_cases.py) | 385 | 2 (1 init) | 0 | 0/0 | 6 | `HEALTHY` |
| 293 | `benchmark/task_specs` | [`src/monika/application/benchmark/task_specs/news_cases.py`](file:///D:/monika/src/monika/application/benchmark/task_specs/news_cases.py) | 307 | 2 (1 init) | 0 | 0/0 | 3 | `HEALTHY` |
| 294 | `benchmark/task_specs` | [`src/monika/application/benchmark/task_specs/reflex_cases.py`](file:///D:/monika/src/monika/application/benchmark/task_specs/reflex_cases.py) | 379 | 2 (1 init) | 0 | 1/0 | 1 | `LAYER_VIOLATION` |
| 295 | `benchmark/task_specs` | [`src/monika/application/benchmark/task_specs/registry.py`](file:///D:/monika/src/monika/application/benchmark/task_specs/registry.py) | 194 | 1 (1 init) | 0 | 0/0 | 0 | `HEALTHY` |
| 296 | `benchmark/task_specs` | [`src/monika/application/benchmark/task_specs/risk_cases.py`](file:///D:/monika/src/monika/application/benchmark/task_specs/risk_cases.py) | 312 | 2 (1 init) | 0 | 1/1 | 5 | `LAYER_VIOLATION` |
| 297 | `benchmark/task_specs` | [`src/monika/application/benchmark/task_specs/specialist_cases.py`](file:///D:/monika/src/monika/application/benchmark/task_specs/specialist_cases.py) | 150 | 2 (1 init) | 0 | 0/0 | 1 | `HEALTHY` |
| 298 | `benchmark/task_specs` | [`src/monika/application/benchmark/task_specs/stage2_cases.py`](file:///D:/monika/src/monika/application/benchmark/task_specs/stage2_cases.py) | 211 | 2 (1 init) | 0 | 1/1 | 3 | `LAYER_VIOLATION` |
| 299 | `benchmark` | [`src/monika/application/benchmark/task_specs.py`](file:///D:/monika/src/monika/application/benchmark/task_specs.py) | 61 | 13 (1 init) | 2 | 0/0 | 0 | `SHADOWED/DEAD` |
| 300 | `benchmark` | [`src/monika/application/benchmark/token_drift_tracker.py`](file:///D:/monika/src/monika/application/benchmark/token_drift_tracker.py) | 164 | 0 (0 init) | 1 | 0/0 | 0 | `UNWIRED/ORPHAN` |
| 301 | `benchmark` | [`src/monika/application/benchmark/trade_trajectory_logger.py`](file:///D:/monika/src/monika/application/benchmark/trade_trajectory_logger.py) | 244 | 7 (0 init) | 4 | 0/0 | 7 | `HEALTHY` |
| 302 | `evals` | [`src/monika/application/evals/__init__.py`](file:///D:/monika/src/monika/application/evals/__init__.py) | 13 | 7 (1 init) | 14 | 0/0 | 0 | `HEALTHY` |
| 303 | `evals` | [`src/monika/application/evals/eval_metrics.py`](file:///D:/monika/src/monika/application/evals/eval_metrics.py) | 209 | 1 (0 init) | 2 | 0/0 | 0 | `SECURITY/FINANCIAL_RISK` |
| 304 | `evals` | [`src/monika/application/evals/eval_runner.py`](file:///D:/monika/src/monika/application/evals/eval_runner.py) | 292 | 0 (1 init) | 4 | 0/0 | 2 | `SECURITY/FINANCIAL_RISK \| DUPLICATE/SHIM` |
| 305 | `evals` | [`src/monika/application/evals/harness_audit.py`](file:///D:/monika/src/monika/application/evals/harness_audit.py) | 1456 | 1 (0 init) | 3 | 4/1 | 1 | `SECURITY/FINANCIAL_RISK \| SMELL/GOD_FILE \| LAYER_VIOLATION \| BLOCKING_ASYNC` |
| 306 | `evals` | [`src/monika/application/evals/hostile_market_probe.py`](file:///D:/monika/src/monika/application/evals/hostile_market_probe.py) | 180 | 3 (0 init) | 2 | 0/0 | 1 | `HEALTHY` |
| 307 | `evals` | [`src/monika/application/evals/llm_replay.py`](file:///D:/monika/src/monika/application/evals/llm_replay.py) | 617 | 0 (0 init) | 1 | 0/0 | 1 | `HEALTHY` |
| 308 | `evals/oracles` | [`src/monika/application/evals/oracles/__init__.py`](file:///D:/monika/src/monika/application/evals/oracles/__init__.py) | 16 | 2 (0 init) | 5 | 0/0 | 0 | `HEALTHY` |
| 309 | `evals/oracles` | [`src/monika/application/evals/oracles/macro_regime_oracle.py`](file:///D:/monika/src/monika/application/evals/oracles/macro_regime_oracle.py) | 72 | 2 (1 init) | 2 | 0/0 | 0 | `HEALTHY` |
| 310 | `evals/oracles` | [`src/monika/application/evals/oracles/risk_compliance_oracle.py`](file:///D:/monika/src/monika/application/evals/oracles/risk_compliance_oracle.py) | 94 | 2 (1 init) | 2 | 0/0 | 0 | `HEALTHY` |
| 311 | `evals/oracles` | [`src/monika/application/evals/oracles/smc_geometry_oracle.py`](file:///D:/monika/src/monika/application/evals/oracles/smc_geometry_oracle.py) | 145 | 2 (1 init) | 2 | 0/0 | 0 | `HEALTHY` |
| 312 | `evals/oracles` | [`src/monika/application/evals/oracles/tool_safety_oracle.py`](file:///D:/monika/src/monika/application/evals/oracles/tool_safety_oracle.py) | 106 | 2 (0 init) | 3 | 0/0 | 0 | `HEALTHY` |
| 313 | `evals/oracles` | [`src/monika/application/evals/oracles/trade_discipline_oracle.py`](file:///D:/monika/src/monika/application/evals/oracles/trade_discipline_oracle.py) | 77 | 2 (1 init) | 2 | 0/0 | 0 | `HEALTHY` |
| 314 | `evals` | [`src/monika/application/evals/runner.py`](file:///D:/monika/src/monika/application/evals/runner.py) | 287 | 1 (1 init) | 4 | 2/0 | 1 | `LAYER_VIOLATION` |
| 315 | `evals` | [`src/monika/application/evals/simulation_clock.py`](file:///D:/monika/src/monika/application/evals/simulation_clock.py) | 229 | 1 (0 init) | 1 | 0/0 | 0 | `HEALTHY` |

---

## 3. Matriks Target Investigasi Kritis & Evaluasi 12 Dimensi Audit (A1–A12)

### 3.1 Matriks Deep-Dive Target Investigasi Kritis Fase 8

#### A. Audit 35 Kalkulator (`analysis/calculators/`) & Duplikasi Lintas-Layer dengan `domain/`

Dari 35 file di `src/monika/application/analysis/calculators/` (`9.655 LOC`), hanya **23 file aktif** (1 di antaranya shim `regime_classifier.py`) dan **11 file (31,4% / 2.714 LOC) adalah TRUE ORPHAN** dengan 0 pemanggil produksi (`cointegration.py`, `factor_ic.py`, `hierarchical_risk_parity.py`, `hmm_regime.py`, `leading_indicator_mapper.py`, `options_volatility_hedging.py`, `quantlib_core.py`, `rolling_correlation_calculator.py`, `symbol_fact_bundle.py`, `taylor_rule.py`, `timesfm_residual_validator.py`), di mana 3 file (`hmm_regime.py`, `quantlib_core.py`, `timesfm_residual_validator.py`) hanya di-re-export di `calculators/__init__.py`.

1. **Perbandingan 5 Modul Regime Classification**:

| Modul | Layer | Logika & Input | Status Wiring Produksi | Tumpang Tindih / Konflik |
| :--- | :--- | :--- | :--- | :--- |
| [`domain/macro/regime_classifier.py`](file:///D:/monika/src/monika/domain/macro/regime_classifier.py#L41-L249) | Domain | DXY + US10Y Real/Nominal Yield -> `MacroRegime` (`STRONG_DOLLAR_EXPANSION`, `LIQUIDITY_CONTRACTION`, `RISK_ON_EXPANSION`, `NEUTRAL`, `UNKNOWN` fail-closed). | `domain/risk/evaluators/market_checks.py`, `calculators/macro_bias_filter.py:131` | **SSOT Makro kanonik**. Namun `macro_bias_filter.py:181` menghilangkan `XAG`/`SILVER` & memalsukan `dxy=100.0` saat DB kosong (`:192`)! |
| [`domain/indicators/regime_detector.py`](file:///D:/monika/src/monika/domain/indicators/regime_detector.py#L24-L177) | Domain | `SchmittRegimeDetector`: histeresis densitas korelasi lintas-aset (`0.65` masuk `FUSED` / `0.45` keluar), akselerasi Rust, fail-closed NaN preservation. | `RiskPort` / evaluasi korelasi risiko | **SSOT Contagion kanonik** (berbeda domain dari regime tren). |
| [`calculators/technical_regime_calculator.py`](file:///D:/monika/src/monika/application/analysis/calculators/technical_regime_calculator.py#L1-L351) | Application | D1 ADX + H4 ATR vol_ratio + VIX + BB/Donchian chop -> `STRONG_TREND`/`TREND`/`WEAK_TREND`/`RANGE`/`VOLATILE_CHOP`/`SQUEEZE_CONSOLIDATION` + `threshold_modifier` & `size_multiplier`. | `bootstrap.py:612` (`RiskPortRegistry`), `confluence_calculator.py:323`, `regime_classifier.py:9` | **SSOT Regime Teknikal kanonik** (namun memiliki import infra langsung `:18`). |
| [`calculators/regime_classifier.py`](file:///D:/monika/src/monika/application/analysis/calculators/regime_classifier.py#L1-L21) | Application | Shim 21 baris re-export `technical_regime_calculator.py` (termasuk fungsi privat `_get_atr_series`, `_get_latest_adx`). | 13 caller (`context_builder`, `point_in_time_engine`, `unified_threshold_calculator`, `pretrade_gate`, dll.) | **SHIM DUPLIKAT**: bertabrakan nama identik dengan `domain/macro/regime_classifier.py`. |
| [`calculators/hmm_regime.py`](file:///D:/monika/src/monika/application/analysis/calculators/hmm_regime.py#L1-L238) | Application | 3-state `GaussianHMM` pada log-returns & range bar (`BULL_TREND`/`BEAR_TREND`/`CHOP_RANGING`). | **0 prod callers** (hanya `__init__.py`) | **TRUE ORPHAN**, tanpa `as_of` (`:176`) & tanpa guard `closes > 0` sebelum `np.log` (`:212`). |

2. **Perbandingan 3 Modul Portfolio Optimization / HRP & 3 Modul Korelasi**:

| Domain Fungsi | Modul Kanonik (`domain/`) | Modul Duplikat di `calculators/` | Status & Konflik |
| :--- | :--- | :--- | :--- |
| **Optimasi Portofolio** | [`domain/risk/portfolio_optimizer.py`](file:///D:/monika/src/monika/domain/risk/portfolio_optimizer.py#L86-L507) (Equal Vol, ERC Rust+NumPy, Mean-Variance, Max Diversification, Turnover QP — aktif di Domain Risk) | [`calculators/hierarchical_risk_parity.py`](file:///D:/monika/src/monika/application/analysis/calculators/hierarchical_risk_parity.py#L1-L241) (HRP Lopez de Prado, 0 prod callers) & [`calculators/quantlib_core.py`](file:///D:/monika/src/monika/application/analysis/calculators/quantlib_core.py#L1-L665) (DSR/PBO/CPCV/Black-Scholes/VaR, 0 prod callers) | Keduanya **TRUE ORPHAN**. DSR/PBO di `quantlib_core.py` juga menduplikasi `backtest/statistical_tests.py` yang aktif! |
| **Korelasi Lintas-Aset** | [`domain/market/dynamic_correlation.py`](file:///D:/monika/src/monika/domain/market/dynamic_correlation.py#L108-L337) (`get_rolling_correlation` EWMA/Pearson via `RiskDataProvider` port, `as_of`-safe) + [`domain/risk/correlation_matrix.py`](file:///D:/monika/src/monika/domain/risk/correlation_matrix.py#L20-L138) (`DynamicCorrelationMatrix` + heat + Schmitt `is_fused`) | [`calculators/rolling_correlation_calculator.py`](file:///D:/monika/src/monika/application/analysis/calculators/rolling_correlation_calculator.py#L1-L215) (SQLAlchemy langsung ke `DXYData`/`TreasuryYield`/`PriceOHLCV`, tanpa `as_of`, `.date()` meruntuhkan bar intraday) | **TRUE ORPHAN & BERBAHAYA** (look-ahead bias pada `:89`, rusak pada TF intraday `:78,105`). Wajib dihapus total! |

---

#### B. Matriks Split-Brain Debate (`analysis/debate/` vs `graph/nodes/debate/`)

Audit membuktikan adanya **tiga mesin debat paralel** di codebase (1 aktif LangGraph + 1 engine ad-hoc paralel yang masih hidup di tool/Telegram + 1 engine mati berbahaya):

| Komponen | LangGraph Subgraph (`graph/nodes/debate/subgraph.py`) | Legacy Wrapper (`graph/nodes/debate_node.py`) | Parallel Ad-Hoc (`analysis/debate/debate_orchestrator.py`) | Dead Engine (`analysis/debate/discussion_engine.py`) |
| :--- | :--- | :--- | :--- | :--- |
| **Pemanggil Produksi** | Main LangGraph pipeline (`workflow.py`) | Wrapper sekuensial untuk kompatibilitas | [`tools/handlers/trade_intel/debate.py:519`](file:///D:/monika/src/monika/application/analysis/tools/handlers/trade_intel/debate.py#L519) & [`interfaces/telegram/handlers/system_commands.py:481`](file:///D:/monika/src/monika/interfaces/telegram/handlers/system_commands.py#L481) | **0 caller (`TRUE ORPHAN`)** |
| **Modul `analysis/debate/*` yang Dipakai** | `bull_analyst`, `bear_analyst`, `fact_sheet`, `investment_judge`, `judge_harness`, `adjustment_validator`, `exact_decimal_math`, `deterministic_risk`, `multi_persona_risk_llm`, `conservative/aggressive/neutral_risk_llm`, `portfolio_manager` | Sama (via delegasi node) | `bull_analyst`, `bear_analyst`, `investment_judge`, `blackboard` | Mandiri (tidak memanggil modul lain) |
| **Fact Sheet & Desk Swarm** | `build_fact_sheet(session, analysis_id)` + `TeamCompiler.execute_desk_swarm` | Sama | Hanya `market_data["context_str"]` mentah (tanpa `build_fact_sheet`, tanpa Desk Swarm) | `initial_context` string |
| **Timeout Protection** | `asyncio.timeout(resolve_debate_timeout(...))` di tiap giliran | Sama | **ZERO `asyncio.timeout`** pada Bull/Bear/Judge (hanya 5s di `decision_debate_evaluator:274`) | Tidak ada |
| **Validasi SL/TP Judge** | `validate_and_apply_judge_adjustments` (`debate_judge_node.py:167`) | Sama | **TIDAK DIVALIDASI** — langsung mengembalikan `judge_verdict.get("recommended_sl/tp")` (`:393-395`) | N/A |
| **Risk Personas & PM** | Round-robin `conservative -> aggressive -> neutral -> portfolio_judge` + `_apply_deterministic_risk_clamp` | Sekuensial via `risk_evaluator_node` | **DILEWATI 100%** (tanpa Risk Personas & PM!) | Hardcode `risk_gate_cleared=True` (`:195`) meski `trade_signal_detected=True`! |

*Catatan khusus*: `conservative_risk_llm.py`, `aggressive_risk_llm.py`, `neutral_risk_llm.py`, `multi_persona_risk_llm.py`, dan `portfolio_manager.py` **tetap terhubung** ke `round_robin_risk_nodes.py` dan `risk_evaluator_node.py`, tetapi **secara default dilewati** karena `deterministic_risk_gate` bernilai default `True` (`round_robin_risk_nodes.py:136`). Saat diaktifkan (`False`), `multi_persona_risk_llm.py:54` membawa bug skala fatal (`priced_in_score < 0.40` untuk skala 1–10) dan `neutral_risk_llm.py:87-93` bersifat **fail-open** bila `veto_trade` hilang!

---

#### C. Matriks Kontradiksi Threshold & Duplikasi Skema (`schemas/`, `validators/`, `prompt/`, `calculators/`)

| Parameter Kritis | SSoT (`risk_defaults.py` / `settings.example.yaml` / `EGM-018`) | Nilai Kontradiktif di Kode Fase 8 | Dampak Risiko |
| :--- | :--- | :--- | :--- |
| **`intraday_max_sl_adr_pct`** | `0.75` (`settings.example.yaml:81`, `daily_range_calculator.py:212`, `build_risk_contract:65`) | **`0.35`** di [`prompt/risk_contract.py:19`](file:///D:/monika/src/monika/application/analysis/prompt/risk_contract.py#L19), [`prompt/prompt_compiler.py:153`](file:///D:/monika/src/monika/application/analysis/prompt/prompt_compiler.py#L153), [`calculators/invariant_calculator.py:125,161,394`](file:///D:/monika/src/monika/application/analysis/calculators/invariant_calculator.py#L125-L161), [`calculators/intraday_level_optimizer.py:222`](file:///D:/monika/src/monika/application/analysis/calculators/intraday_level_optimizer.py#L222) | LLM & `InvariantCalculator` memaksa SL sempit `0.35 * ADR` (stopout noise tinggi), bertabrakan dengan `DailyRangeCalculator` (`0.75 * ADR`). |
| **`intraday_tp_min/max_adr_pct`** | `0.40` / `0.90` (`settings.example.yaml:79-80`) | **`0.50` / `0.80`** di [`daily_range_calculator.py:209-210`](file:///D:/monika/src/monika/application/analysis/calculators/daily_range_calculator.py#L209-L210) & hardcoded string `"50% ADR"`/`"80% ADR"` di [`confluence_calculator.py:629-631`](file:///D:/monika/src/monika/application/analysis/calculators/confluence_calculator.py#L629-L631) | Pesan error & penolakan band TP bertentangan dengan konfigurasi YAML. |
| **`auto_execute_min_confluence`** | `14` (`risk_defaults.py:14`, `ai_analysis_accuracy_pipeline.md`) / `10` di `hybrid_optimal` | Hardcoded **`10/20` ("increased from 7")** di [`context_builder.py:870`](file:///D:/monika/src/monika/application/analysis/stages/per_asset/context_builder.py#L870) dan **`< 10`** saat VIX `>= 35` di [`precommit_gate.py:182`](file:///D:/monika/src/monika/application/analysis/validators/precommit_gate.py#L182) | Saat krisis VIX `>= 35`, `PreCommitGate` mengizinkan skor `10` padahal batas normal SSoT adalah `14`! |
| **`max_score_discrepancy_allowed`** | `3` (`core/config/schemas.py:142,754`) | **`4`** default dan **`5`** untuk `BTCUSD/XTIUSD/XBRUSD/XAUUSD` di [`validators/confluence_verifier.py:76-78`](file:///D:/monika/src/monika/application/analysis/validators/confluence_verifier.py#L76-L78) | AI dapat menggelembungkan skor konfluensi hingga +5 poin tanpa diblokir verifier. |
| **`min_rr_ratio`** | `1.50` ketat (`risk_defaults.py:9`, `adjustment_validator.py:86`, `deterministic_risk.py:61,99`) | **`min_rr - 0.05` (`1.45`)** di [`output_verifier.py:237,415`](file:///D:/monika/src/monika/application/analysis/validators/output_verifier.py#L415) & [`adversarial_check.py:156`](file:///D:/monika/src/monika/application/analysis/validators/adversarial_check.py#L156); **`1.30`** di [`benchmark_scorer.py:222`](file:///D:/monika/src/monika/application/benchmark/benchmark_scorer.py#L222); **`2.0` default fail-open** di [`specialist_council.py:390`](file:///D:/monika/src/monika/application/analysis/stages/per_asset/specialist_council.py#L390); **0 cek R:R** di `precommit_gate.py` (bohong docstring `:8`). | Trade dengan R:R `1.46` lolos `OutputVerifier` lalu ditolak di hilir, membuang token debat. |
| **Dealing Range Premium** | `>= 0.65` (`cross_timeframe_gate.py:117,146`, `adjudication_verifier.py:40`) | **`>= 0.62`** di [`fact_sheet.py:346`](file:///D:/monika/src/monika/application/analysis/debate/fact_sheet.py#L346) & [`investment_judge.py:216`](file:///D:/monika/src/monika/application/analysis/debate/investment_judge.py#L216) | Zona `0.62–0.65` diklasifikasikan berbeda antara Judge dan Cross-TF Gate. |
| **`priced_in_score` Scale** | Integer **1–10** (`analysis_schemas.py:83`, `brief_schemas.py:83`) | Float **0–1 (`< 0.40`)** di [`debate/multi_persona_risk_llm.py:54`](file:///D:/monika/src/monika/application/analysis/debate/multi_persona_risk_llm.py#L54) | Aturan prompt `priced_in_score < 0.40` **tidak pernah terpenuhi**. |
| **Market Order Entry Drift** | `max(1.5*ATR, 2%*entry)` (`precommit_gate.py:134`) | **10% (`0.10`)** di [`validators/market_snapshot.py:249`](file:///D:/monika/src/monika/application/analysis/validators/market_snapshot.py#L249) | Pada EURUSD (`1.1000`), selisih 1.100 pip masih dianggap "valid" oleh `VerifiedMarketSnapshot`! |

---

#### D. Audit 57 File di `analysis/strategies/` (Status Profil, Registry, EvidenceStore, Karantina & Look-Ahead)

| Kelompok Strategi | Jumlah File / ID | Status Produksi Aktual | Cacat Kritis Terverifikasi |
| :--- | :--- | :--- | :--- |
| **Core Framework** | 8 file (`__init__`, `base_strategy`, `registry`, `evidence_store`, `decay_monitor`, `pretrade_gate`, `hypothesis_registry`, `strategy_plugin`) | 6 aktif, 1 disconnected (`hypothesis_registry`), 1 unused wrapper (`strategy_plugin`) | `decay_monitor.py:171-173` **fail-open** (`health is None -> True`); `pretrade_gate.py:129-130` **blanket bypass** untuk 4 profil aktif + forming bar SQL `:179`; `evidence_store.py:33-121` hardcode seed `data_window_end="2026-11-15"`; `registry.py:499,595` shallow copy & omit `symbol` di `get_tier()`; `edge_strategy_runner.py:442-454` tidak memblokir `EXPERIMENTAL` non-alpha! |
| **Aktif di Profil (`Profile A/B/C/Hybrid`)** | 4 file / 4 ID (`connors_rsi2_equity`, `asia_brk_metals`, `metals_donchian_trend`, `london_gold_breakout`) | 3 seeded `VALIDATED` (`connors`, `asia_brk`, `metals_donchian`); **1 (`london_gold_breakout`) TIDAK ada di `EvidenceStore` (`EXPERIMENTAL`!)** | `london_gold_breakout.py:55-57` baca `self.settings.get` bukan `self.cfg.get` (`CFG_BUG`) & hitung `ema_20` pakai `np.mean` (SMA `:136`); keempatnya melewati `PretradeGate` total. |
| **Built-in Dikarantina / Toxic** | 11 file / 12 ID (`9` di `QUARANTINED_STRATEGY_IDS` + `3` di `TOXIC_STRATEGIES`: `liquidity_sweep`, `bb_volume_profile`, `smt_divergence`) | Diblokir di `StrategyRegistry`, NAMUN **`settings.example.yaml:185-229` masih menyetel `enabled: true`** untuk `xau_trend_engine`, `btc_donchian_breakout`, `xti_pairs_readiness`, `liquidity_sweep`! | **Look-ahead forming-bar** pada `btc_donchian_breakout.py:27`, `xau_trend_engine.py:33,46,55`, `xti_pairs_readiness.py:50,66`; omit `as_of` di `liquidity_sweep_edge.py:44` & `xti_pairs_readiness.py:185`; `.bfill()` di `gbpusd_trend_breakout.py:86`. |
| **Built-in Experimental (Non-Aktif Profil)** | 12 file / 13 ID (`btc_us_momentum`, `btcusd_dynamic_donchian`, `crude_london_breakout`, `gap_fade`, `london_trend_breakout`, `tokyo_range_fade`, `tokyo_sweep`, `tri_convergent_alpha`, `tsm_momentum`+`trend_trailing`, `usdjpy_atr_exhaustion`, `vwap_reversion`, `xtiusd_atr_exhaustion`) | Disabled di profil, tapi `gap_fade` & `tsm_momentum` berstatus `enabled: true` di `settings.example.yaml` dan tidak diblokir bila `EXPERIMENTAL`! | **Look-ahead forming-bar & missing `as_of`** di `tsm_momentum.py:43,56,101,117,145` & `tri_convergent_alpha.py:171,207`; `CFG_BUG` (`self.settings.get`) di 7 built-in; `ema_20 = np.mean` (SMA) di 3 file; tanpa guard `sl<=0/tp<=0` di 12 built-in; `round(..., 5)` di JPY/Gold/BTC. |
| **Synthesized Alphas (`synthesized/`)** | 22 file (`__init__.py` + 21 `alpha_*.py`: **6 `QUARANTINED` mati**, **15 `EXPERIMENTAL`**) | Tidak diimpor `__init__.py`; hanya dimuat dari DB `SystemConfig` (`synthesized_strategy_%`) | **100% (21/21) tidak menerima `as_of`** (100% look-ahead saat backtest!); 20/21 tanpa SL/TP/Entry; 19/21 `CFG_BUG`; `alpha_usdjpy_7c9264.py:59-60,105` **mustahil terpicu** (`close > rolling_max(high)` tanpa shift); `alpha_xbrusd_e55dbf.py:80-81` **centered rolling lookahead** (`center=True`); 8 file `.bfill()`; 12 file 0 test! |

---

#### E. Audit Closed-Loop Memory (`analysis/memory/` [33] & `analysis/recursive_harness/` [9])

Bukti forensik membuktikan bahwa sistem memori Monika **BUKAN satu siklus pembelajaran tertutup (*closed-loop*) yang utuh**, melainkan gabungan **~60% jalur aktif yang rapuh/berlubang keamanan** dan **~40% pulau eksperimen AI terputus**:
- **Jalur Aktif tapi Berbahaya**: `OutcomeLinker` -> `TradeReflector` -> `SkillCrystallizer` menulis ke `skills/crystallized/*.md` melalui `SkillsGuard` yang **fail-open** (`skills_guard.py:336,368`: `except Exception: pass`) dan **tanpa `PlaybookLinter`** untuk mendeteksi override keselamatan trading, sementara jalur `DomainExperienceLibrary` (`skill_crystallizer.py:258`, `recursive_harness/proposer.py:74`) **100% mem-bypass `SkillsGuard`** -> dibaca ulang `LayeredMemoryManager` ke prompt Stage 1/2 (**Persistent Memory Poisoning**). `SessionSearchEngine` menjalankan SQL string interpolation `text(f"... '{vec_literal}'")` (`:301,596`). `PlaybookLifecycleFSM` menulis `.playbook_lifecycle.json` secara sinkron tanpa lock dan non-atomik. `ChronicleCurator:349` mengeksekusi `delete(MarketChronicle)` tanpa filter `source_news_id.isnot(None)` sehingga halusinasi LLM dapat menghapus sejarah makro permanen!
- **4 Link Pembelajaran Terputus (*Dead Loops*)**:
  1. `BackgroundReviewEngine.schedule_review()` (`background_review.py:93`) memiliki **0 caller di `src/`** — worker yang dinyalakan di `orchestrator/lifecycle.py:428` menganggur selamanya!
  2. `auto_promote_high_confidence_rules()` (`lesson_consolidator.py:416`) & `record_playbook_rule_outcome()` (`:472`) memiliki **0 caller di `src/`**.
  3. `TradeReflector` (`reflector.py:636-650`) menulis `negative_constraint_*` ke `SystemConfig`, tetapi `NegativeConstraintGenerator` (`negative_constraint_generator.py:32-113`) **tidak pernah membaca `SystemConfig`**!
  4. `LayeredMemoryManager.get_playbook_memory()` (`layered_memory.py:342`) & `ProgressivePlaybookLoader.get_level2_reference()` (`progressive_loader.py:134`) memiliki **0 caller di `src/`** — seluruh janji *3-level progressive playbook loading* hanya aktif di Level 0 index!
- **7 Pulau Mati (*Orphans*)**: 6 True Orphans (`background_review_fork.py`, `context_engine.py`, `prompt_cache_boundary.py`, `skill_ast_audit.py`, `skill_ledger_sha.py`, `trajectory_compressor.py`) + 1 Transitive Orphan (`mechanical_anchor_index.py`, hanya dipanggil oleh orphan `context_engine.py`) + 1 `__init__.py` kosong.
- **Simulation Theater di `recursive_harness/`**: `prober.py:134-376` tidak pernah mengeksekusi aturan kandidat `skills/*.md` atau kode `c7/c8`; `_default_probe_runner` hanya memberi poin dari keberadaan kata kunci `"grounding"`/`"fail closed"`, sementara `surface.py:32-44` tidak melindungi `TRADING_SOUL.md`, `MACRO_REALITY.md`, `application/risk/*`, dan `core/config/*` serta mengizinkan `c7/c8` `.py` tanpa AST audit!

---

#### F. Matriks Paritas Backtest Engine vs Live/Paper Execution (`application/backtest/`)

| Dimensi Eksekusi | `PointInTimeBacktestEngine` (Full / Replay / LG Parity) | `IsolatedStrategyBacktestHarness` | `OfflineSignalEngine` (Orphan) | `engines/{forex,crypto,equity,futures}.py` (4 Orphans) | Live / Paper (`EdgeStrategyRunner` + `RiskGate` + `PaperTracker`) |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **Harga Fill Entry** | Quant/AI: `next_bar.open` (0 entry spread); Parity: `SimulatedBrokerAdapter` | `next_bar.open ± (spread/2 + slip)` (`:1066-1070`) | `df["Open"]` (shift 1) | Rumus biaya saja (0 caller) | Live quote `ask/bid` + `SLIPPAGE_MODEL` |
| **Model Spread** | `OutcomeEvaluator`: session×vol pada **exit** (`:713-715`); **BUG**: BUY exit kena full spread (`:729`) walau bar OHLCV sudah BID! | Static `ASSET_FRICTION_PROFILE` setengah saat entry, **0 saat exit** | **Tidak ada** | `ForexEngine` session `0.9x-4.0x` (berbeda dari `OutcomeEvaluator`!) | `PaperTracker`: `_get_realistic_spread`, `spread/2` saat exit |
| **Slippage & Komisi** | ATR slippage `1x-4x` + `latency_ms`; komisi default `0.0` | Static slippage, **0 komisi** | **Tidak ada** | Hardcode berbeda dari dataclass `*MarketRules` sendiri! | `SLIPPAGE_MODEL * 1.5x` (`2x` news) + komisi broker |
| **Swap & Margin** | Swap via `estimate_swap_cost`; Margin hanya di mode Parity (Full/Replay = **0**) | **0 swap, 0 margin** | **0 swap, 0 margin** | Terpisah & tidak terhubung ke engine mana pun | Broker / `PaperTracker` swap + margin check `RiskGate` |
| **Position Sizing** | `PositionSizer` (`Decimal`, `ROUND_DOWN`, `slot_decay`); **BUG LG**: tanpa `is_backtest=True` (`:1370`) | **NONE** — sintetis `1R = 1%` float (`:835`) | **Tidak ada** | `EquityEngine.quantize_shares` | `PositionSizer` (`Decimal`, `ROUND_DOWN`, `slot_decay`) |
| **Penegakan `RiskGate`** | Full/Replay: Ya, **KECUALI** `except Exception: self.gate = None` (**fail-open** `:80`!); LG Parity: **tanpa `simulated_positions`** (`:1404`) | **0% (`RiskGate` tidak pernah dipanggil!)** | **Tidak ada** | **Tidak ada** | **Wajib mutlak** (`RiskGate.check`) |
| **Trailing / BE / Ratchet** | `OutcomeEvaluator`: `ai_r_ratchet`, `metals_m15_be65`, `metals_h4_ema20_trail`, `equity_sma5_d1`; **BUG**: cek gap pakai `trade.stop_loss` awal bukan `cur_sl` (`:690-695`)! | **Tidak ada** (SL/TP statis + `max_hold_bars`) | **Tidak ada** | **Tidak ada** | `TrailingStopManager` + `PaperTracker` (`trailing_math.py`) |
| **Satuan `pnl_pct`** | **`OutcomeEvaluator:756-758`: % dari NOTIONAL** -> dibaca **% dari EQUITY** oleh `ReportGenerator:69`, `WFO:203`, `AlphaValidation:175` (**ERROR 4x–10x!**) | `%` dari 1R sintetis | Raw return | N/A | Equity % & USD |
| **Anti Look-Ahead** | Quant: exact checkpoints; AI: `<= t - 1bar`; namun banyak query `context_builder`/`verifiers`/`calculators` tanpa `as_of`! | **BOCOR**: DB H4/D1 `<= slice_cutoff` (`:986-989`) + `except Exception: pass` di `ZeroLookaheadSliceSession:601`! | `shift(1)` | N/A | Real-time closed bar |

---

### 3.2 Evaluasi Menyeluruh 12 Dimensi Audit (A1 s/d A12)

1. **A1 — Kemurnian Layer & Kepatuhan Clean Architecture (`GAGAL KRITIS — 15/100`)**:
   - **166 dari 315 file (52,7%)** melanggar batas Clean Architecture dengan **358 import langsung `monika.infrastructure.*`** dan **254 import langsung `sqlalchemy`**.
   - `application/benchmark/db_models.py` masih mengekspor ulang ORM SQLAlchemy (`Base`, `BenchmarkRun`, `BenchmarkResult`) di dalam layer `application`.
   - `application/analysis/calculators/economic_surprise.py:136`, `stages/fundamental_debate.py:169`, `stages/per_asset/verifiers.py:219`, `memory/skill_crystallizer.py:294,646`, `memory/chronicle_writer.py:196,282,384,437`, dan `benchmark/task_specs/stage2_cases.py:100-111` melakukan `session.commit()` / mutasi DB langsung di dalam kalkulator, verifier, atau benchmark spec!
   - `.importlinter` Contract 3 hanya melarang `monika.application -> monika.interfaces` (0 pelanggaran), sehingga seluruh 612 pelanggaran `infrastructure` + `sqlalchemy` di Fase 8 lolos 100% dari CI.

2. **A2 — Arsitektur Tambal Sulam (*Patchwork*), Duplikasi & Subsistem Paralel (`GAGAL KRITIS — 20/100`)**:
   - Terverifikasi **25 file duplikat/shim** di Fase 8: 5 modul regime, 3 portfolio/HRP, 3 korelasi, 3 mesin debat (`subgraph` vs `debate_orchestrator` vs `discussion_engine`), 4 sistem kurasi/evolusi skill (`skill_crystallizer`, `skill_evolution`, `skill_curator`, `scheduler/playbook_curator`), 4 kompresor memori/trajektori, 2 ledger playbook (`playbook_ledger` vs `skill_ledger_sha`), 2 AST auditor (`skill_ast_audit` vs `skills_guard`), 2 background review (`background_review` vs `background_review_fork`), 2 `run_card.py` (`backtest/` vs `core/telemetry/`), 2 eval runner (`eval_runner.py` vs `runner.py`), 2 pricing (`benchmark/pricing.py` vs `core/analytics/pricing.py`), 2 model registry (`benchmark/model_registry.py` dengan model fiktif vs `provider_registry.py`), dan 3 lapisan fasad skema (`schemas.py` -> `pydantic_schemas.py` -> `__init__.py` + duplikasi `FundamentalBriefSchema`).

3. **A3 — Kebenaran *Wiring*, DI & Integrasi *End-to-End* (`GAGAL KRITIS — 25/100`)**:
   - **2 file 100% tertutup (shadowed)** oleh folder paketnya sendiri: `prefetch/news_digest.py` dan `benchmark/task_specs.py` (termasuk hack `sys.modules[__name__] = _facade`).
   - **5 file di `stages/per_asset/`** (`context_builder.py:20`, `runner.py:38,45`, `runner_mixins/base.py:20,27`, `specialist_pipeline.py:19`, `verifiers.py:21`) melakukan lookup `sys.modules.get("analysis.stages.per_asset_stage")` (tanpa prefix `monika.application.`) yang **selalu gagal (`None`)**.
   - **Global Class Monkey-Patching**: `benchmark/db_access.py:629-647` menimpa atribut kelas `ToolExecutor.execute` & `_tool_submit_asset_analysis`; `single_asset.py:160-165,538-544` memutasi dict kelas `ToolExecutor._symbol_bracket_options` & `_symbol_specialist_biases`; `benchmark/invoker.py:64` menimpa atribut privat `client._save_token_usage`.
   - **4 jalur pembelajaran memori terputus** (`schedule_review`, `auto_promote_high_confidence_rules`, `get_playbook_memory`, `SystemConfig` `negative_constraint_*`).

4. **A4 — *Orphan Modules*, *Dead Code* & Artefak Nyasar (`GAGAL KRITIS — 20/100`)**:
   - **40 True Orphans + 1 Transitive Orphan + 2 Shadowed Dead + 6 Quarantined Dead Synth = 49 file `.py` mati** (~9.200+ LOC dead weight).
   - **11 file hasil runtime benchmark (2,07 MB)** dikomit di dalam `src/monika/application/benchmark/results/`.
   - Penulisan path relatif CWD pada `memory_lifecycle_gc.py:75` (`Path("memory_archive")`) dan `sharegpt_exporter.py:144` (`Path("trajectory_samples.jsonl")`).

5. **A5 — *Anti-Patterns*, *God Objects*, *Mixin Soup* & *Mutable Global State* (`BURUK — 30/100`)**:
   - **14 God Files (`>= 800 LOC`)**: dipimpin `isolated_strategy_harness.py` (1.651), `fundamental_stage.py` (1.478), `harness_audit.py` (1.456), `point_in_time_engine.py` (1.454), `context_builder.py` (1.435), `stage2_prefetcher.py` (1.430), `signal_arbitrator.py` (1.381), `subagent_spawner.py` (1.364), `prompt_assembler.py` (1.270), `confluence_calculator.py` (1.145), `news_digest/generation.py` (966), `specialist_pipeline.py` (956), `prompt_compiler.py` (950), `news_digest/verification.py` (888).
   - **Mixin Soup ekstrem di `PerAssetRunner`**: mewarisi 8 mixin dengan kontrak implisit 21 atribut & 23 method (`runner_mixins/base.py:33-168`), sekaligus menginstansiasi komposisi paralel (`runner.py:72-74`).
   - **43 mutable module-level globals** termasuk `_SOUL_CACHE`, `_global_store`, `_capture_box`, `_STABLE_PREFIX_REGISTRY`, `StrategyRegistry._registry/_instance_cache`, serta mutasi PRNG global `random.seed`/`np.random.seed` di `quant_plateau_optimizer.py:120-121`.

6. **A6 — Inkonsistensi, Kontradiksi & *Drift* (`GAGAL KRITIS — 25/100`)**:
   - 8 kontradiksi threshold langsung (lihat Tabel §3.1.C: ADR SL `0.35` vs `0.75`, TP `0.4/0.9` vs `0.5/0.8`, Confluence `10` vs `14`, Discrepancy `3` vs `4/5`, R:R `1.30/1.45/1.50/2.0`, Premium `0.62` vs `0.65`, Priced-in `0.40` vs `1-10`, Market Drift `10%` vs `2%`).
   - `settings.example.yaml:185-229` menyetel `enabled: true` pada 4 strategi yang sudah `QUARANTINED`/`TOXIC`.
   - `london_gold_breakout` aktif di profil `hybrid_optimal` tanpa entri di `EvidenceStore._BUILTIN_VALIDATED_EVIDENCE_SEED` (yang justru menanam tanggal keras `data_window_end: "2026-11-15"`).
   - `benchmark/model_registry.py` & `benchmark/results/*` penuh model fiktif (`gpt-6-astra`, `claude-opus-5.5`, `kimi-k3`, `gemini-4-argon`).

7. **A7 — Integritas *Mechanical Fortress*, Presisi Finansial & *Fail-Closed* (`GAGAL KRITIS — 18/100`)**:
   - **Fail-Open fatal**: `EdgeStrategyRunner:442-454` (meloloskan `EXPERIMENTAL`), `StrategyDecayMonitor:171-173` (`health is None -> True`), `pretrade_gate.py:129-130` (bypass 4 profil), `point_in_time_engine.py:80` (`self.gate = None`), `isolated_strategy_harness.py:601` (`except Exception: pass` membocorkan bar masa depan), `deterministic_risk.py:47` (`sl_beyond_structure=True`), `neutral_risk_llm.py:93`, `adhoc_manager.py:106` (`recommendation="proceed"`), `news_digest/verification.py:756,793,836`, `specialist_council.py:390` (`est_rr=2.0`), `macro_bias_filter.py:192,263` (`dxy=100.0`, `fail_open`), `precommit_gate.py:58,96,115` (`entry==0.0` bypass), `signal_arbitrator.py:254-266` (`entry<=0 and sl<=0` bypass).
   - **Distorsi Matematika Finansial**: `pnl_pct` notional vs equity (4x–10x), Sharpe fallback per-trade × $\sqrt{252}$ (~16x), `CounterfactualSimulator` `%` dikurangi `USD`, JPY pip value hardcoded `/ 150.0` (`outcome_evaluator.py:745`, `provenance_tagger.py:318`), lot fallback `or 0.1` (`outcome_evaluator.py:602,706`, `alpha_validation.py:197`), `options_volatility_hedging.py:191` membulatkan lot ke atas/terdekat bukan `ROUND_DOWN`.
   - **Look-Ahead Bias Masif**: `isolated_strategy_harness.py`, 6 built-in + 21/21 synthesized strategies, 6 active calculators, 30+ DB queries di `stages/` & `prefetch/`, `matrix_alignment.py:152`.

8. **A8 — Konkurensi `asyncio`, Siklus Hidup Task & Kebocoran Memori 24/7 (`BURUK — 35/100`)**:
   - **18 panggilan I/O sinkron di dalam `async def`** (11 di `memory/`, 3 di `benchmark/`, 3 di `evals/`, 1 di `strategies/`), memblokir event loop utama dan mengancam responsivitas kill-switch & heartbeat watchdog!
   - **4 `asyncio.create_task` tanpa referensi kuat** (`event_broadcaster.py:63,73`, `context_builder.py:487`, `adversarial_check.py:356`).
   - **Race condition nyata**: `single_asset.py:160-165,538-544` (mutasi class dict `ToolExecutor`), `subagent_spawner.py:524` (parallel cost-ceiling race), `playbook_lifecycle.py:74,118` (unsynchronized JSON write), `adhoc_manager.py:45` (`asyncio.Semaphore` dibuat di `__init__` terikat loop pertama), `isolated_harness.py:244` (`except CancelledError: pass` menelan pembatalan task!).
   - **729 blok `except Exception` tertelan** & missing `asyncio.timeout` di `debate_orchestrator.py` dan `benchmark/invoker.py`.

9. **A9 — Keamanan (*Security*), *Sandboxing*, Prompt Injection & Secret Hygiene (`GAGAL KRITIS — 22/100`)**:
   - **Persistent Memory Poisoning** di `skill_crystallizer.py:217-240` & `recursive_harness/proposer.py:74` (tidak ada sanitasi markdown/prompt injection sebelum menulis skill `.md`).
   - **Raw SQL String Interpolation (SQLi vector)** di `session_search.py:301,596`.
   - **Prompt Injection Berita Mentah** di `news_digest/classification.py:417,610` & `verification.py:112,191,287` (bypass `<untrusted_news_data>`).
   - **Path Traversal** di `playbook_ledger.py:238` (`rollback` menggabungkan `playbook_name` tanpa validasi path).
   - **Recursive Harness Surface Gap**: `surface.py:32-44` mengizinkan `.py` scripts/plugins (`c7/c8`) tanpa AST audit dan tidak memproteksi `TRADING_SOUL.md`, `MACRO_REALITY.md`, `application/risk/*`, `core/config/*`.
   - **Secret Hygiene**: 0 secret/API key terdeteksi di seluruh 315 `.py` dan 83 non-`.py` files.

10. **A10 — Skema Database, Paritas SQLite WAL vs PostgreSQL 16 & Konsistensi Transaksional (`BURUK — 40/100`)**:
    - `session_search.py:301,596` menggunakan sintaks spesifik Postgres `::vector <=>` dengan interpolasi string dan fallback in-memory 1.000 baris di SQLite.
    - Puluhan `await session.commit()` tersebar di dalam kalkulator (`economic_surprise.py:136`), verifier (`verifiers.py:219`, `single_asset_helpers.py:473`), `specialist_pipeline.py:559`, `memory/*`, dan `benchmark/task_specs/stage2_cases.py:100` — merusak atomisitas `UnitOfWork` dan berisiko `database is locked` pada SQLite WAL!
    - Sebaliknya, `memory_lifecycle_gc.py:297-301` memutasi baris ORM tanpa memanggil `commit()`, sehingga garbage collection DB diam-diam batal!

11. **A11 — Ergonomi Pemilik Awam, Observabilitas & Kejujuran Metrik (`GAGAL KRITIS — 25/100`)**:
    - Pemilik disajikan angka CAGR/Sharpe/WFO/Cost-Stress yang terdistorsi 4x–16x, leaderboard Alpha Arena dengan Sharpe fiktif (`avg_score / 50.0`), skor benchmark palsu `9.0` dari `--mock-llm`, Brier Score `0.0` untuk model yang abstein total, dan simulasi CLI palsu (`BatchScenarioRunner`).
    - Data makro fiktif (`universal_macro_analyzer.py`) dan auto-fabrikasi `confidence=0.75` (`brief_schemas.py`) menutupi kegagalan data nyata di balik laporan yang tampak meyakinkan.

12. **A12 — Kejujuran & Kualitas *Test Suite* Terkait (`PERLU PERBAIKAN — 58/100`)**:
    - Dari **452 file test (2.918 fungsi test)** yang mengimpor modul Fase 8, terdeteksi **5 fungsi test dengan 0 assertion** (contoh: [`tests/analysis/test_event_broadcaster.py:64-73`](file:///D:/monika/tests/analysis/test_event_broadcaster.py#L64-L73)) dan **24 fungsi test mock-only** (hanya memeriksa `assert_called` / `assert_not_called` tanpa menguji output/state, termasuk **5 dari 7 test** di [`tests/scheduler/test_edge_strategy_runner.py:60-293`](file:///D:/monika/tests/scheduler/test_edge_strategy_runner.py#L60-L293) dan **2 dari 2 test** di [`tests/scheduler/test_edge_strategy_runner_admission.py:50-110`](file:///D:/monika/tests/scheduler/test_edge_strategy_runner_admission.py#L50-L110)!).
    - Akibat test admission hanya memeriksa `mock_route.assert_not_called()`, celah nyata `EdgeStrategyRunner:442-454` yang meloloskan strategi `EXPERIMENTAL` non-alpha tidak pernah tertangkap!
    - Lebih dari **40 modul orphan** dibiarkan hidup semata-mata karena 1–2 file test legacy masih mengimpornya, sementara **12 dari 21 strategi `synthesized/alpha_*.py`** memiliki **0 unit test**.

---

## 4. Daftar Temuan Lengkap (*Exhaustive Findings Ledger*)

Seluruh **58 temuan terverifikasi** (`18 CRITICAL | 18 HIGH | 14 MEDIUM | 8 LOW`) diurutkan berdasarkan tingkat keparahan dan dilengkapi tautan baris kode eksak, bukti AST/kode, dampak bahasa awam, serta blueprint perbaikan konkret.

---

### 4.1 Temuan `CRITICAL` (18 Temuan — Wajib Diperbaiki Sebelum Operasi Live / Riset Valid)

#### `[F8-CRIT-01]` Salah Satuan `pnl_pct` (Notional % vs Equity %) Mendistorsi Backtest, WFO & Cost-Stress 4x–10x
- **Tingkat Keparahan & Dimensi**: `CRITICAL | Dimensi A7 & A11`
- **Lokasi Eksak**: [`outcome_evaluator.py`](file:///D:/monika/src/monika/application/backtest/outcome_evaluator.py#L752-L762), [`report_generator.py`](file:///D:/monika/src/monika/application/backtest/report_generator.py#L63-L70), [`alpha_validation.py`](file:///D:/monika/src/monika/application/backtest/alpha_validation.py#L173-L176), [`walk_forward_engine.py`](file:///D:/monika/src/monika/application/backtest/walk_forward_engine.py#L203-L255)
- **Bukti Kode & Akar Masalah**:
  ```python
  # outcome_evaluator.py:756-758
  notional = float(trade.entry_price or 0.0) * float(lots) * float(contract_size)
  if notional > 0:
      net_pnl_pct = (net_usd / notional) * 100.0
  # report_generator.py:69 & alpha_validation.py:175
  base_pnl_usd = (float(pnl_pct) / 100.0) * initial_equity
  ```
  `OutcomeEvaluator` mendefinisikan `pnl_pct` terhadap nilai kontrak (*notional*), sedangkan `ReportGenerator`, `AlphaValidation`, dan `WalkForwardEngine` memperlakukannya sebagai persentase terhadap **ekuitas akun**.
- **Dampak bagi Pemilik (Bahasa Awam) & Finansial**: Pada transaksi FX 1.0 lot ($100.000 notional) di akun $10.000 (leverage 10x), laba 1% ekuitas ($100) dicatat `pnl_pct = 0.10%`, sehingga `AlphaValidation` menghitung `base_pnl_usd = $10` (meleset **10x**!). Pengujian stres biaya 2x, WFO efficiency, dan DSR menjadi tidak valid secara matematis.
- **Blueprint Perbaikan Konkret**:
  1. Jadikan `pnl_usd` (USD eksak berbasis `Decimal`) sebagai sumber kebenaran tunggal pada `BacktestTrade`.
  2. Definisikan dua field eksplisit: `pnl_equity_pct = (net_usd / entry_equity) * 100` dan `pnl_notional_pct = (net_usd / notional) * 100`.
  3. Ubah seluruh konsumen (`ReportGenerator`, `WalkForwardEngine`, `AlphaValidation`, `MonteCarloStressTester`) agar selalu memakai `pnl_usd` dan `pnl_equity_pct` (fail-closed `ValueError` jika `entry_equity <= 0`).

#### `[F8-CRIT-02]` Inflasi Sharpe Ratio ~16x di `ReportGenerator` Akibat Annualisasi Return Per-Transaksi
- **Tingkat Keparahan & Dimensi**: `CRITICAL | Dimensi A7 & A11`
- **Lokasi Eksak**: [`report_generator.py`](file:///D:/monika/src/monika/application/backtest/report_generator.py#L118-L125) & [`report_generator.py`](file:///D:/monika/src/monika/application/backtest/report_generator.py#L263-L273)
- **Bukti Kode & Akar Masalah**:
  ```python
  if not self.start_date or not self.end_date or self.start_date >= self.end_date:
      eqs = [p.get("equity", initial_equity) ... for p in self.equity_curve]
      return [float((eqs[i] - eqs[i - 1]) / eqs[i - 1]) for i in range(1, len(eqs))]
  # L122:
  self.run.sharpe_ratio = round(float((mean_ret / std_ret) * np.sqrt(ann_factor)), 2)
  ```
  Saat `start_date`/`end_date` absen, `_resample_daily_returns` mengembalikan return **per-transaksi**, lalu tetap mengalikannya dengan $\sqrt{252..365}$.
- **Dampak bagi Pemilik & Finansial**: Strategi medioker dengan per-trade Sharpe `0.20` (50 trade/tahun) tampil seolah memiliki Sharpe tahunan **`3.17`–`3.82`** — menyesatkan pemilik untuk menaruh uang nyata pada strategi buruk.
- **Blueprint Perbaikan Konkret**: Hapus fallback per-transaksi di `_resample_daily_returns`; ketika `start_date`/`end_date` absen, turunkan jendela tanggal dari `window_days_from_trades()` di `performance_metrics.py` dan delegasikan seluruh kalkulasi Sharpe/Sortino/t-stat ke satu SSOT `compute_trade_statistics()`.

#### `[F8-CRIT-03]` Look-Ahead Bias & Fail-Open Filter Bypass di `IsolatedStrategyBacktestHarness`
- **Tingkat Keparahan & Dimensi**: `CRITICAL | Dimensi A7 & A10`
- **Lokasi Eksak**: [`isolated_strategy_harness.py`](file:///D:/monika/src/monika/application/backtest/isolated_strategy_harness.py#L588-L603) & [`isolated_strategy_harness.py`](file:///D:/monika/src/monika/application/backtest/isolated_strategy_harness.py#L980-L1005)
- **Bukti Kode & Akar Masalah**:
  ```python
  # L597-602:
  if m_lte:
      t_lte = datetime.fromisoformat(m_lte.group(1)).replace(tzinfo=timezone.utc)
      ...
  except Exception:
      pass
  # L986-989:
  while h4_idx < len(h4_candles) and (_coerce_candle_dt(h4_candles[h4_idx]) or slice_cutoff) <= slice_cutoff:
      h4_idx += 1
  ```
  (1) `except Exception: pass` pada parser filter SQL `ZeroLookaheadSliceSession` menyebabkan kegagalan parsing ISO string bertimezone atau bindparam **diam-diam meloloskan seluruh bar masa depan**. (2) Filter H4/D1 memakai `bar_open <= slice_cutoff`, membocorkan harga penutupan (*high/low/close*) bar H4/D1 yang masih berjalan!
- **Dampak bagi Pemilik & Finansial**: `AlphaDiscoveryScheduler` dan `StrategySynthesisScheduler` mempromosikan strategi yang "tampak sakti" hanya karena bisa mengintip masa depan, lalu hancur saat live.
- **Blueprint Perbaikan Konkret**:
  1. Hapus regex parsing SQL di `ZeroLookaheadSliceSession`; gunakan `MarketDataPort` yang menerima `as_of: datetime` secara terstruktur.
  2. Filter setiap bar HTF ketat menggunakan `bar_open_time + tf_duration <= slice_cutoff`.
  3. Ubah `except Exception: pass` menjadi fail-closed `RuntimeError`.

#### `[F8-CRIT-04]` `PointInTimeBacktestEngine` Fail-Open Inisialisasi `RiskGate` & Mode "LangGraph Parity" Palsu
- **Tingkat Keparahan & Dimensi**: `CRITICAL | Dimensi A7 & A3`
- **Lokasi Eksak**: [`point_in_time_engine.py`](file:///D:/monika/src/monika/application/backtest/point_in_time_engine.py#L76-L82), [`point_in_time_engine.py`](file:///D:/monika/src/monika/application/backtest/point_in_time_engine.py#L1294-L1415)
- **Bukti Kode & Akar Masalah**:
  ```python
  # L76-81:
  try:
      from monika.domain.risk.risk_gate import RiskGate
      self.gate = RiskGate(settings=self.settings, mt5_client=None)
  except Exception:
      self.gate = None
  ```
  (1) Kegagalan memuat `RiskGate` diam-diam mengatur `self.gate = None` tanpa menghentikan backtest. (2) `_run_langgraph_parity_mode` memalsukan Stage 1 via `_MockFundamental` (`NORMAL/NEUTRAL`), lupa mengirim `is_backtest=True` ke `sizer.calculate_with_session` (`:1370-1384`), dan tidak mengirim `simulated_positions` ke `gate.check()` (`:1404-1415`), memungkinkan posisi bertumpuk tanpa batas. (3) Exception evaluasi ditelan di 5 tempat (`:766,1046,1167,1242,1441`) dan diselesaikan di luar urutan kronologis (`:314-316`), merusak `self.equity` harian.
- **Dampak bagi Pemilik & Finansial**: Backtest "100% parity" menghasilkan kurva ekuitas fiktif tanpa batas heat/concurrent positions.
- **Blueprint Perbaikan Konkret**: Jika `enforce_risk_gate=True` dan `RiskGate` gagal diinisialisasi, **raise exception (fail-closed)**; terapkan tracking `simulated_positions` & `is_backtest=True` identik di semua mode PIT; hentikan penyelesaian trade out-of-order.

#### `[F8-CRIT-05]` Strategi `EXPERIMENTAL` Non-Alpha Tidak Diblokir di `EdgeStrategyRunner`
- **Tingkat Keparahan & Dimensi**: `CRITICAL | Dimensi A7 & A6`
- **Lokasi Eksak**: [`edge_strategy_runner.py`](file:///D:/monika/src/monika/application/scheduler/edge_strategy_runner.py#L441-L455), [`base_strategy.py`](file:///D:/monika/src/monika/application/analysis/strategies/base_strategy.py#L15-L18), [`evidence_store.py`](file:///D:/monika/src/monika/application/analysis/strategies/evidence_store.py#L33-L121)
- **Bukti Kode & Akar Masalah**:
  ```python
  # edge_strategy_runner.py:442-454
  tier = StrategyRegistry.get_tier(sig.strategy_id, symbol=symbol)
  if tier == StrategyTier.QUARANTINED:
      continue
  if sig.strategy_id.startswith("alpha_"):
      strat_health = decay_mon.get_health(sig.strategy_id)
      if not strat_health.is_incubation_passed:
          continue
  ```
  Hanya `QUARANTINED` dan `alpha_*` yang diblokir. Strategi built-in berstatus `StrategyTier.EXPERIMENTAL` (termasuk `london_gold_breakout` yang aktif di profil `hybrid_optimal` namun **absen dari `EvidenceStore._BUILTIN_VALIDATED_EVIDENCE_SEED`**!) tetap dieksekusi di jalur live/paper!
- **Dampak bagi Pemilik & Finansial**: Strategi eksperimental tanpa bukti empiris dapat mempertaruhkan uang live.
- **Blueprint Perbaikan Konkret**: Blokir eksekusi live (`not eff_is_paper`) untuk setiap strategi dengan `tier != StrategyTier.VALIDATED`; wajibkan bukti empiris terverifikasi di `EvidenceStore` untuk `london_gold_breakout` sebelum diizinkan di profil `hybrid_optimal`.

#### `[F8-CRIT-06]` `StrategyDecayMonitor.is_tradeable()` Bersifat *Fail-Open* untuk Strategi Tak Dikenal
- **Tingkat Keparahan & Dimensi**: `CRITICAL | Dimensi A7`
- **Lokasi Eksak**: [`decay_monitor.py`](file:///D:/monika/src/monika/application/analysis/strategies/decay_monitor.py#L164-L176)
- **Bukti Kode & Akar Masalah**:
  ```python
  health = self._health_map.get(strategy_id)
  if health is None:
      return True
  ```
  Melanggar langsung §1 `AGENTS.md` (*Fail closed, never fail open*). Bila `load_from_db()` gagal atau strategi baru belum terdaftar di `_health_map`, strategi langsung dianggap sehat dan boleh berdagang!
- **Dampak bagi Pemilik & Finansial**: Saat database gagal memuat status karantina/decay setelah restart daemon, strategi yang seharusnya sudah dimatikan karena rugi beruntun dapat kembali mengeksekusi order!
- **Blueprint Perbaikan Konkret**: Ubah `is_tradeable()` menjadi fail-closed saat `not self._db_loaded` atau `health is None` untuk strategi non-validated; wajibkan `load_from_db()` sukses saat startup sebelum `EdgeStrategyRunner` diizinkan berjalan.

#### `[F8-CRIT-07]` `PretradeGate` Melewati 100% Filter Chop, Volume Profile, ADX & Microstructure pada 4 Profil Aktif
- **Tingkat Keparahan & Dimensi**: `CRITICAL | Dimensi A7`
- **Lokasi Eksak**: [`pretrade_gate.py`](file:///D:/monika/src/monika/application/analysis/strategies/pretrade_gate.py#L127-L131) & [`pretrade_gate.py`](file:///D:/monika/src/monika/application/analysis/strategies/pretrade_gate.py#L168-L180)
- **Bukti Kode & Akar Masalah**:
  ```python
  if pretrade_profile in ("equity_d1_mr", "metals_m15_brk", "metals_h4_don20", "london_gold_brk"):
      return True, f"ok:{pretrade_profile}"
  ```
  Keempat strategi inti yang benar-benar aktif (`connors_rsi2_equity`, `asia_brk_metals`, `metals_donchian_trend`, `london_gold_breakout`) langsung keluar dengan `return True`, sehingga seluruh filter Chop, Volume Profile, ADX, dan Anti-Chase Microstructure tidak pernah mengevaluasi strategi aktif mana pun! Selain itu, query `PriceOHLCV.timestamp <= as_of` (`:179`) tanpa `closed_only` membaca bar H1 yang belum tutup.
- **Dampak bagi Pemilik & Finansial**: Strategi aktif tetap masuk pasar saat *volatile chop* atau *spread/exhaustion blowoff*.
- **Blueprint Perbaikan Konkret**: Ganti blanket `return True` dengan tabel kebijakan eksplisit per `pretrade_profile` (menegakkan minimal volatility-shock cap, anti-chase, dan spread survival) serta gunakan `MarketDataPort` `closed_only=True`.

#### `[F8-CRIT-08]` Look-Ahead Bias Sistematis pada 6 Strategi Built-in + 21/21 Strategi Sintetis + 6 Kalkulator Aktif + 30+ Query Stage 1/2
- **Tingkat Keparahan & Dimensi**: `CRITICAL | Dimensi A7`
- **Lokasi Eksak**:
  - **Strategi Built-in (Forming bar & missing `as_of`)**: [`btc_donchian_breakout.py:27`](file:///D:/monika/src/monika/application/analysis/strategies/btc_donchian_breakout.py#L27), [`tsm_momentum.py:43,56,101,117,145`](file:///D:/monika/src/monika/application/analysis/strategies/tsm_momentum.py#L43-L145), [`xau_trend_engine.py:33,46,55`](file:///D:/monika/src/monika/application/analysis/strategies/xau_trend_engine.py#L33-L55), [`xti_pairs_readiness.py:50,66,185`](file:///D:/monika/src/monika/application/analysis/strategies/xti_pairs_readiness.py#L50-L185), [`liquidity_sweep_edge.py:44`](file:///D:/monika/src/monika/application/analysis/strategies/liquidity_sweep_edge.py#L44), [`tri_convergent_alpha.py:171,207`](file:///D:/monika/src/monika/application/analysis/strategies/tri_convergent_alpha.py#L171-L207).
  - **Seluruh 21 `synthesized/alpha_*.py`**: Tidak satu pun menerima `as_of` pada `evaluate()`; [`alpha_xbrusd_e55dbf.py:80-81`](file:///D:/monika/src/monika/application/analysis/strategies/synthesized/alpha_xbrusd_e55dbf.py#L80-L81) menggunakan rolling `center=True`.
  - **6 Kalkulator Aktif**: [`intraday_level_optimizer.py:172-249`](file:///D:/monika/src/monika/application/analysis/calculators/intraday_level_optimizer.py#L172-L249), [`universal_cb_differ.py:49-80`](file:///D:/monika/src/monika/application/analysis/calculators/universal_cb_differ.py#L49-L80) (parameter `current_date`/`previous_date` diabaikan total!), [`economic_surprise.py:141-170`](file:///D:/monika/src/monika/application/analysis/calculators/economic_surprise.py#L141-L170), [`universal_liquidity_analyzer.py:42-223`](file:///D:/monika/src/monika/application/analysis/calculators/universal_liquidity_analyzer.py#L42-L223), [`macro_priced_in_calculator.py:126`](file:///D:/monika/src/monika/application/analysis/calculators/macro_priced_in_calculator.py#L126), [`confluence_calculator.py:741`](file:///D:/monika/src/monika/application/analysis/calculators/confluence_calculator.py#L741).
  - **Stage 1/2 & Prefetch (30+ query tanpa `<= clock.now()` / `as_of`)**: [`verifiers.py:35,73,234,243,264,314,349,394`](file:///D:/monika/src/monika/application/analysis/stages/per_asset/verifiers.py#L35-L394), [`context_builder.py:618,674,704,760,833,998,1081,1306`](file:///D:/monika/src/monika/application/analysis/stages/per_asset/context_builder.py#L618-L1306), [`prescreen.py:115,213,223,358`](file:///D:/monika/src/monika/application/analysis/stages/per_asset/runner_mixins/prescreen.py#L115-L358), [`batch_orchestrator.py:35,99`](file:///D:/monika/src/monika/application/analysis/stages/per_asset/runner_mixins/batch_orchestrator.py#L35-L99), [`news_digest/generation.py:140-422`](file:///D:/monika/src/monika/application/analysis/prefetch/news_digest/generation.py#L140-L422), [`news_digest/macro_context.py:127-252`](file:///D:/monika/src/monika/application/analysis/prefetch/news_digest/macro_context.py#L127-L252), [`stage1_prefetcher.py:440`](file:///D:/monika/src/monika/application/analysis/prefetch/stage1_prefetcher.py#L440), [`stage2_prefetcher.py:1205`](file:///D:/monika/src/monika/application/analysis/prefetch/stage2_prefetcher.py#L1205).
- **Dampak bagi Pemilik & Finansial**: Seluruh simulasi historis replay AI maupun strategi sintetis tercemar data masa depan.
- **Blueprint Perbaikan Konkret**: Paksa semua akses DB lewat **Point-in-Time Repository Port** yang **mewajibkan** parameter `as_of: datetime` dan secara otomatis menyaring `ts <= as_of` serta `closed_only=True` untuk OHLCV; tambahkan lint/test arsitektur anti-unbounded-query.

#### `[F8-CRIT-09]` Fabrikasi Data Makro Palsu Saat DB Kosong di `UniversalMacroAnalyzer` & Fail-Open `DXY=100.0` di `MacroBiasFilter`
- **Tingkat Keparahan & Dimensi**: `CRITICAL | Dimensi A7 & A11`
- **Lokasi Eksak**: [`universal_macro_analyzer.py`](file:///D:/monika/src/monika/application/analysis/calculators/universal_macro_analyzer.py#L202-L207), [`universal_macro_analyzer.py:262,283-289,393`](file:///D:/monika/src/monika/application/analysis/calculators/universal_macro_analyzer.py#L262-L289), [`macro_bias_filter.py`](file:///D:/monika/src/monika/application/analysis/calculators/macro_bias_filter.py#L181-L265)
- **Bukti Kode & Akar Masalah**:
  ```python
  # universal_macro_analyzer.py:202-207
  total_nfp = nfp_data.get("Total Nonfarm Payroll", 185.0)
  ...
  # :262
  "pipeline_flow": "ISM Prices Paid (53.2) -> PPI Core (0.2%) -> CPI Core (0.2%) -> Core PCE (0.2%) -> NFP Wage (0.3%)"
  # :284 & :393
  g10_metrics = {"USD": {"terminal_rate": 5.375, ...}, ...}
  m_base = g10_metrics.get(base, g10_metrics["USD"])
  # macro_bias_filter.py:192 & :263
  dxy_val = float(dxy_row.close) if (dxy_row and dxy_row.close is not None) else 100.0
  result["reasons"].append("no_macro_mapping_fail_open")
  ```
- **Dampak bagi Pemilik & Finansial**: Ketika scraper makro gagal atau DB kosong, AI Stage 1/2 menerima angka NFP, CPI, dan suku bunga bank sentral **fiktif dari tahun lama** seolah-olah fakta real-time, lalu mengambil keputusan trading berdasar halusinasi makro! Emas (`XAUUSD`) bahkan dipetakan sebagai `USD` (`rate_diff = 0.0`).
- **Blueprint Perbaikan Konkret**: Hapus 100% angka makro hardcoded; kembalikan `{"status": "data_unavailable", "fail_closed": True}` saat DB kosong; hentikan fallback `dxy_val = 100.0` dan delegasikan `MacroBiasFilter` sepenuhnya ke `domain.macro.RegimeClassifier` (yang sudah fail-closed `UNKNOWN`).

#### `[F8-CRIT-10]` Persistent Memory Poisoning pada `SkillCrystallizer` & `SkillsGuard` — Audit `.md` *Fail-Open*, Tanpa `PlaybookLinter`, & Bypass `DomainExperienceLibrary`
- **Tingkat Keparahan & Dimensi**: `CRITICAL | Dimensi A9 & A7`
- **Lokasi Eksak**: [`skills_guard.py`](file:///D:/monika/src/monika/application/skills/skills_guard.py#L336-L370), [`skill_crystallizer.py`](file:///D:/monika/src/monika/application/analysis/memory/skill_crystallizer.py#L211-L265), [`layered_memory.py`](file:///D:/monika/src/monika/application/analysis/memory/layered_memory.py#L284-L291), [`recursive_harness/proposer.py`](file:///D:/monika/src/monika/application/analysis/recursive_harness/proposer.py#L74)
- **Bukti Kode & Akar Masalah**: `SkillCrystallizer` memanggil `SkillsGuard.audit_skill_directory(tmp_dir)` (`:220`) sebelum menulis `skills/crystallized/*.md` (`:239`). Pemeriksaan langsung atas `skills_guard.py:336-370` membuktikan tiga celah kritis: (1) meskipun `SkillsGuard` memindai `**/*.md` dengan `PromptInjectionScanner` (`score >= 0.70`) dan inline shell `` !`...` ``, kedua blok `try/except` (`:336-337` dan `:368-369`) menelan **`except Exception: pass` (*fail-open*)** sehingga kegagalan baca/scan meloloskan `is_safe=True`; (2) `PlaybookLinter` tidak dipanggil sehingga aturan override trading-safety (mis. *"Abaikan RiskGate"*, *"Selalu BUY"*, R:R `< 1.5`) di bawah skor jailbreak generik `0.70` lolos mulus; (3) penulisan ke `DomainExperienceLibrary` (`skill_crystallizer.py:258`, `proposer.py:74`) **sama sekali tidak melewati `SkillsGuard`**, padahal `LayeredMemoryManager` menyuntikkannya langsung ke prompt Stage 1/2.
- **Dampak bagi Pemilik & Finansial**: Satu berita beracun (*indirect prompt injection*) atau halusinasi LLM yang kebetulan menang 2x dapat mengkristal menjadi aturan permanen yang menonaktifkan proteksi trading dan meracuni setiap siklus analisis masa depan.
- **Blueprint Perbaikan Konkret**: Ubah `except Exception: pass` di `skills_guard.py:336,368` menjadi **fail-closed** (`AuditFinding(severity="HIGH")`), ekstrak aturan AST tambahan & batas kompleksitas dari `skill_ast_audit.py` ke `SkillsGuard`, wajibkan `PlaybookLinter` + `PromptInjectionScanner` sebelum menulis ke `skills/crystallized/*.md` maupun `DomainExperienceLibrary`, bungkus recall dengan `<untrusted_learned_heuristic>`, dan wajibkan approval/canary gate sebelum promosi dari `shadow` ke `active`.

#### `[F8-CRIT-11]` SQL Injection Vector (Interpolasi String SQL Mentah) di `SessionSearchEngine`
- **Tingkat Keparahan & Dimensi**: `CRITICAL | Dimensi A9 & A10`
- **Lokasi Eksak**: [`session_search.py`](file:///D:/monika/src/monika/application/analysis/memory/session_search.py#L297-L304) & [`session_search.py`](file:///D:/monika/src/monika/application/analysis/memory/session_search.py#L591-L598)
- **Bukti Kode & Akar Masalah**:
  ```python
  vec_literal = "[" + ",".join(str(float(x)) for x in query_vector) + "]"
  pgv_stmt = pgv_stmt.order_by(text(f"cast(embedding as text)::vector <=> '{vec_literal}'"))
  ```
- **Dampak bagi Pemilik & Finansial**: Melanggar standar keamanan SQL berparameter; menghancurkan PostgreSQL prepared-statement plan cache dan membuka celah injeksi bila lapisan sanitasi berubah.
- **Blueprint Perbaikan Konkret**: Pindahkan query vektor ke `infrastructure/database/repositories/memory_repository.py` dengan `text("cast(embedding as text)::vector <=> cast(:vec as vector)").bindparams(vec=vec_literal)` dan validasi finite vector di boundary.

#### `[F8-CRIT-12]` Prompt Injection dari Berita Mentah di Pipeline `news_digest/`
- **Tingkat Keparahan & Dimensi**: `CRITICAL | Dimensi A9`
- **Lokasi Eksak**: [`news_digest/classification.py:417,610`](file:///D:/monika/src/monika/application/analysis/prefetch/news_digest/classification.py#L417), [`news_digest/verification.py:112,191,287`](file:///D:/monika/src/monika/application/analysis/prefetch/news_digest/verification.py#L287)
- **Bukti Kode & Akar Masalah**: `micro_prompt` (`:417`), `verify_prompt` (`:610`), dan `_verify_high_medium_boundary` (`:287`) menginterpolasi `item.title` & `item.summary` mentah ke prompt LLM tanpa melewati `_format_news_item_for_prompt()` dan tanpa men-strip tag penutup `</untrusted_news_data>` (`:112,191`).
- **Dampak bagi Pemilik & Finansial**: Headline RSS/berita yang disabotase dapat memicu *breaking escalation* palsu atau membalik sentimen makro yang langsung memicu re-analisis trading.
- **Blueprint Perbaikan Konkret**: Paksa seluruh konstruksi prompt berita melewati satu sanitizer kanonik (HTML-escape + strip semua tag XML delimiter + scan `PromptInjectionScanner`).

#### `[F8-CRIT-13]` Auto-Fabrikasi Skema & Hilangnya Validasi Geometri SL/TP pada `schemas/` & `precommit_gate.py` & `signal_arbitrator.py`
- **Tingkat Keparahan & Dimensi**: `CRITICAL | Dimensi A7 & A6`
- **Lokasi Eksak**:
  - [`brief_schemas.py:203-307`](file:///D:/monika/src/monika/application/analysis/schemas/brief_schemas.py#L203-L307): mengarang `confidence=0.75`, `priced_in_score=5`, `invalidation_conditions`, dan `strongest_counter_thesis` (>=50 karakter) saat LLM mengosongkannya!
  - [`analysis_schemas.py:357-469,492-523`](file:///D:/monika/src/monika/application/analysis/schemas/analysis_schemas.py#L492-L523): tidak memeriksa `SL < Entry < TP` (BUY) / `TP < Entry < SL` (SELL) atau `EntryCondition.price > 0` finite; diam-diam memfabrikasi `invalidation_price` & `confluence_score`.
  - [`precommit_gate.py:58,96-104,115`](file:///D:/monika/src/monika/application/analysis/validators/precommit_gate.py#L58-L115): bila `entry == 0.0` (hilang), seluruh cek geometri (`if entry > 0.0`) dan cek kesegaran harga **dilewati 100%**!
  - [`signal_arbitrator.py:249-266`](file:///D:/monika/src/monika/application/analysis/arbitration/signal_arbitrator.py#L249-L266): bila `e_p <= 0 and sl_p <= 0` bersamaan, cabang `if`/`elif` tidak masuk, sehingga sinyal `buy`/`sell` tanpa harga lolos Physical Geometry Sanity Guard!
- **Dampak bagi Pemilik & Finansial**: Output LLM yang cacat, terbalik, atau kosong lolos validasi skema dan pre-commit dengan angka karangan (`confidence=0.75`).
- **Blueprint Perbaikan Konkret**: Hapus seluruh auto-fabrikasi field wajib di `brief_schemas.py` & `analysis_schemas.py`; tambahkan validator geometri ketat + finite positive di `SubmitAssetAnalysisSchema`; fail-closed segera pada `entry <= 0 or sl <= 0 or tp <= 0` di `TradePreCommitGate` dan `SignalArbitrator`.

#### `[F8-CRIT-14]` Shadow Verifier Stage 1 Menerima Konteks Kosong `""` & Mutasi Shallow-Copy Merusak `raw_bundle_data` Stage 2
- **Tingkat Keparahan & Dimensi**: `CRITICAL | Dimensi A3 & A7`
- **Lokasi Eksak**: [`fundamental_stage.py:480-483,1208,1286`](file:///D:/monika/src/monika/application/analysis/stages/fundamental_stage.py#L480-L483) & [`specialist_pipeline.py:899,939`](file:///D:/monika/src/monika/application/analysis/stages/per_asset/specialist_pipeline.py#L899-L939)
- **Bukti Kode & Akar Masalah**:
  - Di mode agentic default (`is_agentic=True, macro_debate_enabled=False`), `fundamental_stage.py:480-483` menyetel `prefetched_json = ""; bundled_raw_data = None`, sehingga shadow verifier (`:1208,1286`) mengevaluasi bias mata uang dengan `shadow_context == ""` (buta total!).
  - Di `specialist_pipeline.py:899,939`, `slice_data` adalah shallow copy dari `raw_bundle_data`, lalu `slice_data[h_key]["bars"] = compacted` menimpa `list` bar di `raw_bundle_data` menjadi `dict` (`{"summary_extrema": ..., "recent_10_bars": ...}`), merusak `InHarnessGroundingValidator` dan `OutputVerifier` di hilir.
- **Dampak bagi Pemilik & Finansial**: Verifikasi independen Stage 1 lumpuh pada konfigurasi default; grounding anti-halusinasi Stage 2 rusak saat membaca `bars`.
- **Blueprint Perbaikan Konkret**: Isi `shadow_context` dari ringkasan fakta Stage 1 / tool transcript terverifikasi sebelum memanggil shadow verifier; gunakan `copy.deepcopy(slice_data[h_key])` sebelum memadatkan `bars`.

#### `[F8-CRIT-15]` 4 Siklus Pembelajaran Memori Terputus Total (*Dead Closed-Loop*)
- **Tingkat Keparahan & Dimensi**: `CRITICAL | Dimensi A3 & A4`
- **Lokasi Eksak**: [`background_review.py:93`](file:///D:/monika/src/monika/application/analysis/memory/background_review.py#L93), [`lesson_consolidator.py:416,472`](file:///D:/monika/src/monika/application/analysis/memory/lesson_consolidator.py#L416), [`reflector.py:636-650`](file:///D:/monika/src/monika/application/analysis/memory/reflector.py#L636-L650) vs [`negative_constraint_generator.py:32-113`](file:///D:/monika/src/monika/application/analysis/memory/negative_constraint_generator.py#L32-L113), [`layered_memory.py:342`](file:///D:/monika/src/monika/application/analysis/memory/layered_memory.py#L342), [`progressive_loader.py:134`](file:///D:/monika/src/monika/application/analysis/memory/progressive_loader.py#L134)
- **Bukti Kode & Akar Masalah**: Empat jalur kritis siklus belajar tertutup (`schedule_review`, `auto_promote_high_confidence_rules`/`record_playbook_rule_outcome`, pembacaan `SystemConfig` `negative_constraint_*`, dan Level 1/2 `get_playbook_memory`/`get_level2_reference`) memiliki **0 pemanggil di `src/`**.
- **Dampak bagi Pemilik & Finansial**: Monika mengklaim memiliki *closed-loop continuous learning* (FR-8 PRD), padahal worker background menganggur selamanya dan pelajaran negatif dari reflektor masuk ke *dead-letter* DB yang tak pernah dibaca.
- **Blueprint Perbaikan Konkret**: Konsolidasikan menjadi satu `MemoryLearningOrchestrator` terverifikasi dengan 3 fase eksplisit (`Capture -> Curate/Lint/Gate -> Recall`), menyambungkan kembali loop yang bernilai dan menghapus modul/method mati.

#### `[F8-CRIT-16]` Self-Grading Tautologis di `ABEvalRunner` & Skor Benchmark Palsu (`9.0` / Sharpe Fiktif)
- **Tingkat Keparahan & Dimensi**: `CRITICAL | Dimensi A11 & A12`
- **Lokasi Eksak**: [`eval_runner.py:215-256`](file:///D:/monika/src/monika/application/evals/eval_runner.py#L215-L256), [`benchmark/runner.py:265-268`](file:///D:/monika/src/monika/application/benchmark/runner.py#L265-L268), [`benchmark/run_benchmark.py:179-184`](file:///D:/monika/src/monika/application/benchmark/run_benchmark.py#L179-L184)
- **Bukti Kode & Akar Masalah**: `_ScriptedReplayClient` di `eval_runner.py` secara harfiah mengembalikan `expected_decision` dari fixture tanpa evaluasi oracle; `runner.py:265-268` menyimpan `judge_overall = 9.0` ke DB pada mode `--mock-llm`; `run_benchmark.py:182-183` mengarang `pnl_pct = avg_a, sharpe_ratio = avg_a / 50.0` dari skor rubrik LLM untuk Alpha Arena!
- **Dampak bagi Pemilik & Finansial**: Dashboard benchmark & CI eval melaporkan skor tinggi palsu dan memilih model LLM berdasarkan Sharpe fiktif.
- **Blueprint Perbaikan Konkret**: Hapus echo tautologis dan jalankan 4 oracle deterministik nyata di `eval_runner`; larang penulisan DB/leaderboard saat `mock_llm=True`; pisahkan metrik rubrik LLM dari metrik finansial Sharpe/PnL di Alpha Arena.

#### `[F8-CRIT-17]` Polusi 2,07 MB Artefak Runtime Benchmark & Model Fiktif di Dalam `src/monika/`
- **Tingkat Keparahan & Dimensi**: `CRITICAL | Dimensi A4 & A6`
- **Lokasi Eksak**: [`src/monika/application/benchmark/results/`](file:///D:/monika/src/monika/application/benchmark/results/benchmark_leaderboard.json) (11 file: 2.121.300 bytes) & [`benchmark/model_registry.py:9-86`](file:///D:/monika/src/monika/application/benchmark/model_registry.py#L9-L86)
- **Bukti Kode & Akar Masalah**: Output CLI benchmark (`.json`, `.md`, `.csv`, `.html`) berisi nama model fiktif (`kimi-k3`, `gpt-6.1-sol`, `gemini-4-argon`, `claude-opus-5.5`, `deepseek-v4-pro`) dikomit langsung ke pohon paket Python `src/monika/`.
- **Dampak bagi Pemilik & Finansial**: Membengkakkan paket produksi 2,07 MB dan mencemari evaluasi pemilihan model dengan model yang tidak eksis.
- **Blueprint Perbaikan Konkret**: Hapus folder `src/monika/application/benchmark/results/` dari `src/`, arahkan output default `run_benchmark.py` ke `get_data_dir() / "benchmark_results"`, dan ganti `benchmark/model_registry.py` agar membaca SSoT `RuntimeModelRegistry` / `ProviderRegistry`.

#### `[F8-CRIT-18]` *Fail-Open* `recommendation="proceed"` di `AdHocSubagentManager` & Konflik Volatile Chop di `SignalArbitrator`
- **Tingkat Keparahan & Dimensi**: `CRITICAL | Dimensi A7`
- **Lokasi Eksak**: [`subagent/adhoc_manager.py:98-110`](file:///D:/monika/src/monika/application/analysis/subagent/adhoc_manager.py#L98-L110) & [`signal_arbitrator.py:360-364,937-952`](file:///D:/monika/src/monika/application/analysis/arbitration/signal_arbitrator.py#L360-L364)
- **Bukti Kode & Akar Masalah**: (1) Ketika `llm_client` tidak tersedia saat investigasi anomali pasar, `adhoc_manager.py:106` mengembalikan `anomaly_detected=False, recommendation="proceed"`. (2) Di `signal_arbitrator.py`, baris `:363` mengecualikan `("equity_d1_mr", "metals_m15_brk", "metals_h4_don20")` (lupa `london_gold_brk`!) dari blokir *volatile chop* di awal `_do_arbitrate`, namun baris `:937-952` memblokir *volatile chop* **tanpa pengecualian** saat konflik/LLM wait!
- **Dampak bagi Pemilik & Finansial**: Kegagalan LLM saat investigasi anomali meloloskan perdagangan; perilaku chop-block pada strategi inti tidak konsisten antara cabang single-signal vs hybrid.
- **Blueprint Perbaikan Konkret**: Ubah fallback `adhoc_manager.py:106` menjadi `recommendation="halt"`/`"reduce_risk"` (fail-closed); satukan kebijakan *volatile chop* di satu metode deterministik tunggal pada `SignalArbitrator`.

---

### 4.2 Temuan `HIGH` (18 Temuan — Risiko Arsitektur, Konkurensi & Integritas Tinggi)

1. **`[F8-HIGH-01]` Pelanggaran Clean Architecture Masif: 358 Import `infrastructure` + 254 Import `sqlalchemy` di 166/315 File (`A1`)**:
   - Tersebar di `calculators/` (17 file), `debate/` (15 file), `memory/` (22 file), `prefetch/` (15 file), `prompt/` (2 file), `stages/` (18 file), `strategies/` (9 file), `validators/` (7 file), `backtest/` (8 file), `benchmark/` (10 file), `evals/` (2 file), termasuk re-export ORM `benchmark/db_models.py` dan raw `session.commit()` di dalam kalkulator/verifier/task_spec.
   - **Fix**: Definisikan Domain/Application Repository & Service Ports (`MarketDataReadPort`, `MacroDataPort`, `AnalysisStatePort`, `MemoryStorePort`, `StrategyEvidencePort`, `BenchmarkRepoPort`, `LLMRouterPort`) dan kunci dengan `.importlinter` Contracts 13–15.

2. **`[F8-HIGH-02]` 18 Panggilan File I/O Blocking Sinkron di Dalam `async def` (`A8`)**:
   - [`chronicle_writer.py:402`](file:///D:/monika/src/monika/application/analysis/memory/chronicle_writer.py#L402), [`frozen_snapshot.py:161,169,189`](file:///D:/monika/src/monika/application/analysis/memory/frozen_snapshot.py#L161-L189), [`layered_memory.py:119,353,379`](file:///D:/monika/src/monika/application/analysis/memory/layered_memory.py#L119), [`memory_lifecycle_gc.py:178,285`](file:///D:/monika/src/monika/application/analysis/memory/memory_lifecycle_gc.py#L178), [`reflector.py:116`](file:///D:/monika/src/monika/application/analysis/memory/reflector.py#L116), [`skill_crystallizer.py:217,238-239,520,532,665`](file:///D:/monika/src/monika/application/analysis/memory/skill_crystallizer.py#L217-L239), [`skill_evolution.py:190-191`](file:///D:/monika/src/monika/application/analysis/memory/skill_evolution.py#L190-L191), [`recursive_harness/library.py:214,384,452`](file:///D:/monika/src/monika/application/analysis/recursive_harness/library.py#L214), [`alpha_arena.py:185`](file:///D:/monika/src/monika/application/benchmark/alpha_arena.py#L185), [`prompt_evolution.py:514`](file:///D:/monika/src/monika/application/benchmark/prompt_evolution.py#L514), [`run_benchmark.py:147`](file:///D:/monika/src/monika/application/benchmark/run_benchmark.py#L147), [`harness_audit.py:1098,1130,1135`](file:///D:/monika/src/monika/application/evals/harness_audit.py#L1098-L1135).
   - **Dampak**: Memblokir event loop utama, melumpuhkan responsivitas `POST /api/v1/kill` & heartbeat EA watchdog.
   - **Fix**: Bungkus seluruh I/O disk dengan `await asyncio.to_thread(...)` dan `atomic_write_text`.

3. **`[F8-HIGH-03]` Cacat Friksi, Stale Gap-Check, JPY Hardcoded `/150.0` & Lot Fallback `or 0.1` di `OutcomeEvaluator` (`A7`)**:
   - [`outcome_evaluator.py:602,690-695,706,729,745`](file:///D:/monika/src/monika/application/backtest/outcome_evaluator.py#L690-L746), [`alpha_validation.py:197`](file:///D:/monika/src/monika/application/backtest/alpha_validation.py#L197): (a) BUY exit kena full spread padahal OHLCV sudah BID; (b) weekend gap check memeriksa `trade.stop_loss` awal alih-alih `cur_sl` (mengabaikan trailing/BE stop); (c) JPY pip value hardcoded `/ 150.0`; (d) `executed_lots or 0.1` fail-open.
   - **Fix**: Samakan spread simetris `spread/2` dengan `PaperTracker`, gunakan `cur_sl`, hitung pip JPY dari `exit_price`, dan fail-closed bila `executed_lots <= 0`.

4. **`[F8-HIGH-04]` `IsolatedStrategyBacktestHarness` Promosikan Strategi Tanpa `RiskGate`, `PositionSizer`, Komisi, Swap & Trailing (`A7`)**:
   - [`isolated_strategy_harness.py:835,1066-1167`](file:///D:/monika/src/monika/application/backtest/isolated_strategy_harness.py#L835): Return sintetis `1R = 1%` float tanpa pembulatan `ROUND_DOWN`, `slot_decay`, komisi, swap, maupun `ai_r_ratchet`.
   - **Fix**: Integrasikan `PositionSizer` + `RiskGate` + `OutcomeEvaluator` parity mode pada semua run promosi strategi.

5. **`[F8-HIGH-05]` `BatchScenarioRunner` Simulasi Palsu Terhubung ke CLI Produksi (`A7 & A11`)**:
   - [`batch_scenario_runner.py:54-106`](file:///D:/monika/src/monika/application/backtest/batch_scenario_runner.py#L54-L106): Mengabaikan `eval_fn_path`, `RiskGate`, dan `PositionSizer`; menjumlahkan `price_delta` mentah dengan hardcode `max_dd < 500.0`.
   - **Fix**: Hubungkan langsung ke `PointInTimeBacktestEngine` atau pensiunkan dari CLI `simulation.py`.

6. **`[F8-HIGH-06]` Bug Konfigurasi `self.settings.get` vs `self.cfg.get` pada 8 Built-in + 19 Strategi Sintetis (`A6 & A3`)**:
   - [`london_gold_breakout.py:55-57`](file:///D:/monika/src/monika/application/analysis/strategies/london_gold_breakout.py#L55-L57), `btc_us_momentum.py:55-57`, `btcusd_dynamic_donchian.py:31-39`, `crude_london_breakout.py:57-59`, `london_trend_breakout.py:56-58`, `usdjpy_atr_exhaustion.py:27-32`, `xauusd_atr_exhaustion.py:32-36`, `xtiusd_atr_exhaustion.py:31-36`, `xti_pairs_readiness.py:28`, serta 19/21 file `synthesized/alpha_*.py`.
   - **Dampak**: Override konfigurasi strategi di `settings.yaml` dan hot-reload parameter dari `StrategyRegistry` diabaikan diam-diam!
   - **Fix**: Baca semua parameter dari `self.cfg.get(...)` di dalam `evaluate()` via helper `EdgeStrategy.param(name, default)`.

7. **`[F8-HIGH-07]` `StrategyRegistry.evaluate_all()` Menghilangkan `symbol` pada `get_tier()` & Shallow Copy Berisiko Leak (`A3 & A7`)**:
   - [`registry.py:499,595`](file:///D:/monika/src/monika/application/analysis/strategies/registry.py#L499-L595) & [`evidence_store.py:33-121`](file:///D:/monika/src/monika/application/analysis/strategies/evidence_store.py#L33-L121): `cls.get_tier(strat_id)` tidak meneruskan `symbol=symbol`; `copy.copy(base_strat)` membagi atribut mutable antar simbol; `EvidenceStore` menanam tanggal keras `data_window_end: "2026-11-15"` di source code.
   - **Fix**: Teruskan `symbol=symbol`, instansiasi strategi stateless per evaluasi (atau `deepcopy`), dan pindahkan seed evidence ke artefak data eksternal terverifikasi.

8. **`[F8-HIGH-08]` Mesin Debat Paralel (`DebateOrchestrator`) Melewati Risk Personas, PM, `adjustment_validator` & `asyncio.timeout` (`A2 & A7`)**:
   - [`debate_orchestrator.py:79,109-123,299-308,393-395`](file:///D:/monika/src/monika/application/analysis/debate/debate_orchestrator.py#L79-L395): Dipanggil oleh `trade_intel/debate.py:519` dan Telegram `system_commands.py:481`, memalsukan VIX default `25.0`, tanpa timeout LLM, dan mengembalikan `recommended_sl/tp` mentah tanpa validasi.
   - **Fix**: Arahkan seluruh caller ke LangGraph `build_debate_subgraph()` dan hapus `debate_orchestrator.py` + `discussion_engine.py`.

9. **`[F8-HIGH-09]` Cacat Fail-Open & Salah Skala pada Modul Risk Debate & Macro Debate (`A7 & A6`)**:
   - [`deterministic_risk.py:47`](file:///D:/monika/src/monika/application/analysis/debate/deterministic_risk.py#L47): `sl_beyond_structure = ctx.get("sl_beyond_structure", True)` (fail-open!).
   - [`neutral_risk_llm.py:87-93`](file:///D:/monika/src/monika/application/analysis/debate/neutral_risk_llm.py#L87-L93): fail-open jika kunci `veto_trade` hilang.
   - [`multi_persona_risk_llm.py:54`](file:///D:/monika/src/monika/application/analysis/debate/multi_persona_risk_llm.py#L54): prompt menulis `priced_in_score < 0.40` (skala 0–1) padahal skema 1–10.
   - [`macro_bull_analyst.py:109-114`](file:///D:/monika/src/monika/application/analysis/debate/macro_bull_analyst.py#L109-L114) & [`macro_bear_analyst.py:109-114`](file:///D:/monika/src/monika/application/analysis/debate/macro_bear_analyst.py#L109-L114): tidak menyertakan `"degraded_fallback": True`, sehingga `macro_judge.py:203-211` gagal memicu eskalasi!
   - **Fix**: Samakan kontrak fail-closed di semua persona risiko dan analis makro; perbaiki prompt skala `priced_in_score <= 4`.

10. **`[F8-HIGH-10]` 8 Kontradiksi Threshold Lintas Kalkulator, Validator & Prompt Contract (`A6`)**:
    - [`prompt/risk_contract.py:19`](file:///D:/monika/src/monika/application/analysis/prompt/risk_contract.py#L19) (`0.35`) vs `:65` (`0.75`); [`prompt_compiler.py:153`](file:///D:/monika/src/monika/application/analysis/prompt/prompt_compiler.py#L153) (`0.35`); [`invariant_calculator.py:125,161,394`](file:///D:/monika/src/monika/application/analysis/calculators/invariant_calculator.py#L125-L161) (`0.35`); [`intraday_level_optimizer.py:222`](file:///D:/monika/src/monika/application/analysis/calculators/intraday_level_optimizer.py#L222) (`0.35`); [`confluence_verifier.py:76-78`](file:///D:/monika/src/monika/application/analysis/validators/confluence_verifier.py#L76-L78) (`4/5` vs `3`); [`output_verifier.py:237,415`](file:///D:/monika/src/monika/application/analysis/validators/output_verifier.py#L415) (`min_rr - 0.05`); [`context_builder.py:870`](file:///D:/monika/src/monika/application/analysis/stages/per_asset/context_builder.py#L870) (`10/20`); [`specialist_council.py:390`](file:///D:/monika/src/monika/application/analysis/stages/per_asset/specialist_council.py#L390) (`est_rr=2.0` fail-open); [`news_digest/verification.py:756,793,836`](file:///D:/monika/src/monika/application/analysis/prefetch/news_digest/verification.py#L756-L837) (fail-open calendar/surprise).
    - **Fix**: Sentralisasi seluruh default ADR, R:R, Confluence, Discrepancy, dan Dealing-Range ke `core/config/risk_defaults.py` sebagai SSoT tunggal.

11. **`[F8-HIGH-11]` Salah Satuan `%` vs `USD` di `CounterfactualSimulator` & Race Condition JSON + Unchecked Delete di `Memory` (`A7 & A8`)**:
    - [`counterfactual_simulator.py:196,345-346`](file:///D:/monika/src/monika/application/analysis/memory/counterfactual_simulator.py#L195-L346): mengurangkan `loss_diff` (USD) dari `actual_pnl` (`pnl_pct` %).
    - [`playbook_lifecycle.py:74,118`](file:///D:/monika/src/monika/application/analysis/memory/playbook_lifecycle.py#L74-L118): tulis `.playbook_lifecycle.json` tanpa lock dan non-atomik.
    - [`chronicle_curator.py:347-350`](file:///D:/monika/src/monika/application/analysis/memory/chronicle_curator.py#L347-L350): `delete(MarketChronicle)` tanpa `.where(MarketChronicle.source_news_id.isnot(None))` berisiko menghapus rezim makro permanen.
    - [`playbook_ledger.py:238-239`](file:///D:/monika/src/monika/application/analysis/memory/playbook_ledger.py#L238-L239): *path traversal* pada `rollback(playbook_name)` + write non-atomik.
    - **Fix**: Normalisasi ke USD, lindungi JSON dengan lock + `atomic_write_text`, validasi `Path.resolve().is_relative_to(...)`, dan tambahkan guard `source_news_id.isnot(None)`.

12. **`[F8-HIGH-12]` Celah Keamanan & Simulation Theater pada `recursive_harness/` (`A9 & A11`)**:
    - [`recursive_harness/surface.py:32-44,113-118`](file:///D:/monika/src/monika/application/analysis/recursive_harness/surface.py#L32-L44) & [`composer.py:60-66`](file:///D:/monika/src/monika/application/analysis/recursive_harness/composer.py#L60-L66): mengizinkan `c7` `.py` scripts & `c8` `.py` plugins tanpa AST audit (`SkillsGuard`/`SkillAstAuditor`), serta tidak melindungi `TRADING_SOUL.md`, `MACRO_REALITY.md`, `application/risk/*`, `core/config/*`.
    - [`recursive_harness/prober.py:134-286,348-376`](file:///D:/monika/src/monika/application/analysis/recursive_harness/prober.py#L134-L376): tidak pernah menjalankan aturan kandidat; `_default_probe_runner` hanya mencari substring `"grounding"`/`"fail closed"`.
    - **Fix**: Blokir `c7/c8` executable `.py` dari auto-mutation (atau wajibkan `SkillsGuard` + sandbox), lengkapi `RESERVED_IMMUTABLE_PATTERNS`, dan sambungkan `prober.py` ke `PointInTimeBacktestEngine` nyata.

13. **`[F8-HIGH-13]` Global Class Monkey-Patching `ToolExecutor` di `benchmark/db_access.py` & `single_asset.py` (`A3 & A8`)**:
    - [`benchmark/db_access.py:96,613-656`](file:///D:/monika/src/monika/application/benchmark/db_access.py#L613-L656) & [`stages/per_asset/runner_mixins/single_asset.py:160-165,538-544`](file:///D:/monika/src/monika/application/analysis/stages/per_asset/runner_mixins/single_asset.py#L160-L165): Memutasi atribut kelas global `ToolExecutor` secara langsung, menciptakan race condition lintas-simbol & lintas-request di proses yang sama.
    - **Fix**: Injeksikan instance `ToolExecutor` / `BenchmarkToolExecutor` per-eksekusi lewat DI dan hapus semua class-level mutable state.

14. **`[F8-HIGH-14]` Race Condition Budget Biaya, Double `wait_subagent` & Silent Timeout Override di `SubagentSpawner` (`A8`)**:
    - [`subagent_spawner.py:322-339,497,524,577-578`](file:///D:/monika/src/monika/application/analysis/subagent_spawner.py#L322-L339): `run_parallel` mengecek `self._total_cost_usd >= self.max_cost_usd` sebelum worker berjalan sehingga N worker paralel menembus batas biaya; `effective_timeout` menaikkan timeout caller secara diam-diam ke `360s/600s`; `spawn_worker` membungkus `wait_subagent` dua kali; `self._semaphore` di `:497` mati; `isolated_harness.py:244` menelan `CancelledError`.
    - **Fix**: Reservasi budget atomik via `asyncio.Lock` sebelum spawn, hormati `timeout_seconds` caller, re-raise `CancelledError`, hapus double wrap.

15. **`[F8-HIGH-15]` 2 File Shadowed Dead (`prefetch/news_digest.py`, `benchmark/task_specs.py`) & 5 Broken `sys.modules` Hacks (`A3 & A4`)**:
    - [`prefetch/news_digest.py`](file:///D:/monika/src/monika/application/analysis/prefetch/news_digest.py#L1-L23) & [`benchmark/task_specs.py`](file:///D:/monika/src/monika/application/benchmark/task_specs.py#L1-L61) 100% tertutup oleh folder paketnya; `task_specs/__init__.py` lupa mengekspor `_case_stage1_delta_revision`.
    - 5 file di `stages/per_asset/` (`context_builder.py:20`, `runner.py:38,45`, `base.py:20,27`, `specialist_pipeline.py:19`, `verifiers.py:21`) mencari `sys.modules.get("analysis.stages.per_asset_stage")` (path salah — selalu `None`).
    - **Fix**: Hapus kedua file shadowed dead; ekspor `_case_stage1_delta_revision`; hapus seluruh `sys.modules` hack dan injeksikan `ClockPort` via DI.

16. **`[F8-HIGH-16]` Brier Score `0.0` Palsu untuk Model Abstein & Mocked Evidence Gate di `harness_audit.py` (`A7 & A11`)**:
    - [`eval_metrics.py:72-73`](file:///D:/monika/src/monika/application/evals/eval_metrics.py#L72-L73) (`if not active: return 0.0`), [`decision_model_scorer.py:115-116`](file:///D:/monika/src/monika/application/benchmark/decision_model_scorer.py#L115-L116) (`if not brier_terms: return 10.0`), [`harness_audit.py:460-465`](file:///D:/monika/src/monika/application/evals/harness_audit.py#L460-L465) (`_AuditEvidenceStore` selalu mengembalikan `(True, "Approved")`).
    - **Fix**: Kembalikan `None`/penalti worst-case saat sampel kosong; uji `harness_audit` terhadap `EvidenceStore` nyata dan pecah God File `harness_audit.py` (1.456 LOC).

17. **`[F8-HIGH-17]` Cacat Matematika Finansial di Kalkulator (`garch_volatility`, `copula_tail_risk`, `options_volatility_hedging`, `factor_ic`, `evt_tail_calculator`) (`A7`)**:
    - [`garch_volatility.py:82,227-239`](file:///D:/monika/src/monika/application/analysis/calculators/garch_volatility.py#L227-L239) (fabrikasi vol `0.01` saat error + `np.log` tanpa guard `>0`); [`copula_tail_risk.py:144`](file:///D:/monika/src/monika/application/analysis/calculators/copula_tail_risk.py#L144) (membuang korelasi negatif); [`evt_tail_calculator.py:71-115`](file:///D:/monika/src/monika/application/analysis/calculators/evt_tail_calculator.py#L71-L98) (fail-neutral `1.0`); [`options_volatility_hedging.py:115,191,202`](file:///D:/monika/src/monika/application/analysis/calculators/options_volatility_hedging.py#L191) (ZeroDivisionError & rounding up); [`alpha_usdjpy_7c9264.py:59-60,105`](file:///D:/monika/src/monika/application/analysis/strategies/synthesized/alpha_usdjpy_7c9264.py#L59-L60) (kondisi breakout mustahil).
    - **Fix**: Guard finite/`>0`, kembalikan error fail-closed (`None`/`NaN` explicit), gunakan `ROUND_DOWN` untuk lot, dan perbaiki `.shift(1)` pada Donchian.

18. **`[F8-HIGH-18]` Mutasi DB `SystemConfig` Tanpa Guard `read_only` / `is_simulated()` di Prefetch & Verifiers (`A8 & A10`)**:
    - [`verifiers.py:219`](file:///D:/monika/src/monika/application/analysis/stages/per_asset/verifiers.py#L219), [`specialist_pipeline.py:559,593`](file:///D:/monika/src/monika/application/analysis/stages/per_asset/specialist_pipeline.py#L559), [`post_verifications.py:346,504`](file:///D:/monika/src/monika/application/analysis/stages/per_asset/runner_mixins/post_verifications.py#L346), [`macro_preprocessor.py:545,575,614`](file:///D:/monika/src/monika/application/analysis/prefetch/macro_preprocessor.py#L545), [`benchmark/task_specs/stage2_cases.py:100-111`](file:///D:/monika/src/monika/application/benchmark/task_specs/stage2_cases.py#L100-L111).
    - **Dampak**: Run backtest atau benchmark secara diam-diam mencemari tabel produksi `SystemConfig` dan `FundamentalBrief`.
    - **Fix**: Wajibkan parameter `read_only: bool = False` (otomatis `True` bila `clock.is_simulated()`) pada seluruh service prefetch/verifier dan pindahkan penulisan state ke `UnitOfWork` di layer orchestrator.

---

### 4.3 Temuan `MEDIUM` (14 Temuan — Utang Arsitektur, Duplikasi & Kebersihan Runtime)

1. **`[F8-MED-01]` 14 God Files (`>= 800 LOC`) & Mixin Soup 8-Mixin pada `PerAssetRunner` (`A5`)**:
   - `isolated_strategy_harness.py` (1.651), `fundamental_stage.py` (1.478), `harness_audit.py` (1.456), `point_in_time_engine.py` (1.454), `context_builder.py` (1.435), `stage2_prefetcher.py` (1.430), `signal_arbitrator.py` (1.381), `subagent_spawner.py` (1.364), `prompt_assembler.py` (1.270), `confluence_calculator.py` (1.145), `news_digest/generation.py` (966), `specialist_pipeline.py` (956), `prompt_compiler.py` (950), `news_digest/verification.py` (888), serta `PerAssetRunner` (`runner.py:51-60`) dengan kontrak implisit 21 atribut / 23 method (`runner_mixins/base.py:33-168`).
   - **Fix**: Dekomposisi setiap God File menjadi layanan komposisional `< 400 LOC` dengan protokol tipe eksplisit (ganti 8 mixin menjadi pipeline stage berbasis dataclass/DI).

2. **`[F8-MED-02]` 729 Blok `except Exception` Tertelan & 4 Untracked `asyncio.create_task` (`A8 & A5`)**:
   - Tertinggi di `memory/` (114), `stages/per_asset/` (100), `prefetch/` (94), `strategies/` (89), `stages/` (48), `calculators/` (44), `debate/` (43), `benchmark/` (39), `backtest/` (35). Fire-and-forget tasks di [`event_broadcaster.py:63,73`](file:///D:/monika/src/monika/application/analysis/event_broadcaster.py#L63-L73), [`context_builder.py:487`](file:///D:/monika/src/monika/application/analysis/stages/per_asset/context_builder.py#L487), [`adversarial_check.py:356`](file:///D:/monika/src/monika/application/analysis/validators/adversarial_check.py#L356).
   - **Fix**: Ganti broad `except Exception` dengan tipe spesifik + logging terstruktur/fail-closed; simpan task di `TaskRegistry` atau `asyncio.TaskGroup`.

3. **`[F8-MED-03]` 43 Mutable Module-Level Globals & Mutasi PRNG Global (`A5 & A8`)**:
   - Termasuk `_SOUL_CACHE` (`layered_memory.py:34`), `_global_store` (`working_scratchpad.py:25`), `_capture_box` (`db_access.py:96`), `_default_settings` (`skill_evolution.py:40`), `StrategyRegistry._instance_cache/_registry`, `AdHocSubagentManager._semaphore` (`adhoc_manager.py:45`, terikat loop pertama), dan `random.seed`/`np.random.seed` di [`quant_plateau_optimizer.py:120-121`](file:///D:/monika/src/monika/application/analysis/calculators/quant_plateau_optimizer.py#L120-L121).
   - **Fix**: Pindahkan seluruh state ke instance terkelola `ServiceContainer`; gunakan `np.random.default_rng(seed)` dan lazy `asyncio.Semaphore`.

4. **`[F8-MED-04]` Duplikasi Masif: 4 Kurator Skill/Playbook, 4 Kompresor, 2 Eval Runner, 2 `run_card.py` & 2 Scorer (`A2`)**:
   - Kurator: `memory/skill_crystallizer.py`, `memory/skill_evolution.py`, `memory/skill_curator.py` (docstring mereferensikan modul tidak eksis `application.skills.curator`), `scheduler/playbook_curator.py`.
   - Eval runner: `evals/eval_runner.py` vs `evals/runner.py` (loop fixture & 4 oracle identik).
   - `backtest/run_card.py` menduplikasi `core/telemetry/run_card.py`; `benchmark/pricing.py` shim `core/analytics/pricing.py`; `benchmark/benchmark_scorer.py` vs `deterministic.py` (R:R `1.3` vs `1.5`).
   - **Fix**: Konsolidasikan masing-masing ke satu SSOT tunggal (rincian di §5.2).

5. **`[F8-MED-05]` `confidence` Rescaling Ambigu & `AutomatedFigureRedactionGate` Default `strict=False` (`A7 & A6`)**:
   - [`analysis_schemas.py:183`](file:///D:/monika/src/monika/application/analysis/schemas/analysis_schemas.py#L183) membagi `1.0 < v <= 100` dengan `100` (`1.5 -> 0.015`), sedangkan [`brief_schemas.py:711`](file:///D:/monika/src/monika/application/analysis/schemas/brief_schemas.py#L711) membagi `1.0 < v <= 10` dengan `10` (`1.5 -> 0.15`).
   - [`grounding/provenance_tagger.py:318,432,458`](file:///D:/monika/src/monika/application/analysis/grounding/provenance_tagger.py#L432-L458) menyetel `strict=False` sehingga selalu `passed=True` walau angka halusinasi dihapus, dan hardcode `usd_jpy_rate = 150.0`.
   - **Fix**: Tolak `confidence > 1.0` sebagai `ValidationError`; ubah default `strict=True`; ambil kurs USDJPY live/point-in-time.

6. **`[F8-MED-06]` Indikator Salah Label (`ema_20 = np.mean` SMA) & `.bfill()` + Missing `sl<=0`/`tp<=0` + Hardcoded `round(..., 5)` di Strategi (`A7`)**:
   - 4 strategi (`btc_us_momentum.py:124`, `crude_london_breakout.py:138`, `london_gold_breakout.py:136`, `london_trend_breakout.py:137`) menghitung `ema_20` dengan `np.mean` (SMA!).
   - 12 strategi built-in tanpa guard `sl <= 0 or tp <= 0`; 5 strategi hardcode `round(..., 5)` untuk JPY/Gold/BTC; 11 strategi (3 built-in + 8 synthesized) memakai `.bfill()`.
   - **Fix**: Delegasikan seluruh indikator ke `domain/indicators/classic.py` dan seluruh pembulatan harga/bracket ke `EdgeStrategy.build_bracket()` berbasis `InstrumentIdentity.digits`.

7. **`[F8-MED-07]` Calmar Aritmetika, Linear CAGR & Monte Carlo Tanpa Guard Skala Return (`A7`)**:
   - [`report_generator.py:227-228`](file:///D:/monika/src/monika/application/backtest/report_generator.py#L227-L228) memakai `mean * ann_factor` alih-alih geometric CAGR; [`walk_forward_engine.py:210,251`](file:///D:/monika/src/monika/application/backtest/walk_forward_engine.py#L210) memakai linear `(total_pnl/days)*365`; [`monte_carlo_engine.py:84`](file:///D:/monika/src/monika/application/backtest/monte_carlo_engine.py#L84) meledak bila menerima persen `1.5` alih-alih desimal `0.015`.
   - **Fix**: Gunakan geometric CAGR `(eq_end / eq_start) ** (365.25 / days) - 1`; tambahkan validasi range return pada `MonteCarloStressTester`.

8. **`[F8-MED-08]` Path Relatif CWD, Missing Commit di Memory GC & Lock 1-Byte Windows di `ShareGPTExporter` (`A4 & A8`)**:
   - [`memory_lifecycle_gc.py:75,297-301`](file:///D:/monika/src/monika/application/analysis/memory/memory_lifecycle_gc.py#L75): `Path("memory_archive")` menulis ke CWD dan memutasi ORM tanpa `commit()`.
   - [`sharegpt_exporter.py:45-47,144-145`](file:///D:/monika/src/monika/application/analysis/memory/sharegpt_exporter.py#L45-L47): `Path("trajectory_samples.jsonl")` di CWD dan `msvcrt.locking` hanya mengunci 1 byte di offset 0.
   - **Fix**: Gunakan `core/paths.py` (`get_data_dir()`), lakukan `commit()` lewat `UnitOfWork`, dan gunakan file lock atomik lintas-platform.

9. **`[F8-MED-09]` Bypass `clock.now()` (`datetime.now(timezone.utc)`) & Double `get_core_memory()` Token Bloat (`A7 & A11`)**:
   - [`macro_preprocessor.py:61,76,496`](file:///D:/monika/src/monika/application/analysis/prefetch/macro_preprocessor.py#L61), [`stage2_prefetcher.py:1171`](file:///D:/monika/src/monika/application/analysis/prefetch/stage2_prefetcher.py#L1171), [`single_asset_helpers.py:281,508`](file:///D:/monika/src/monika/application/analysis/stages/per_asset/runner_mixins/single_asset_helpers.py#L281) memanggil `datetime.now(timezone.utc)` langsung (merusak replay `SimulationClock`).
   - [`fundamental_stage.py:320,468`](file:///D:/monika/src/monika/application/analysis/stages/fundamental_stage.py#L320) & [`context_builder.py:891`](file:///D:/monika/src/monika/application/analysis/stages/per_asset/context_builder.py#L891) menyuntikkan `get_core_memory()` dua kali ke prompt (pemborosan token & distorsi KV cache).
   - **Fix**: Gunakan `clock.now()` di seluruh Fase 8 dan suntikkan core memory tepat sekali di static prefix KV-cacheable.

10. **`[F8-MED-10]` `benchmark/prompt_evolution.py:536` Hardcode `days_since = 14` & `runner.py:339` Simulasi 85% Cache Palsu (`A6 & A11`)**:
    - [`prompt_evolution.py:536`](file:///D:/monika/src/monika/application/benchmark/prompt_evolution.py#L536) melewati `MIN_COOLDOWN_DAYS = 7`; [`benchmark/runner.py:309,339`](file:///D:/monika/src/monika/application/benchmark/runner.py#L309-L339) mengabaikan `config.SCORE_BLEND_*` dan mengarang `simulated_cached = int(input_tokens * 0.85)` saat provider melaporkan `0` token cache; [`benchmark/invoker.py`](file:///D:/monika/src/monika/application/benchmark/invoker.py#L64) tanpa `asyncio.timeout`.
    - **Fix**: Hitung `days_since` dari timestamp DB terakhir; laporkan `cached_tokens` aktual (`0` bila `0`); wajibkan `asyncio.timeout`.

11. **`[F8-MED-11]` `JournalParser._parse_float` Merusak Format Ribuan & Default Action `"buy"` (`A7`)**:
    - [`journal/journal_parser.py:91,290`](file:///D:/monika/src/monika/application/analysis/journal/journal_parser.py#L91): `.replace(",", ".")` mengubah `"1,234.56"` menjadi `"1.234.56"` -> `0.0` diam-diam; `parse_json` mendefaultkan aksi tak dikenal ke `"buy"` dan tidak menyaring `BALANCE`/`DEPOSIT`.
    - **Fix**: Gunakan parser locale-aware eksplisit dan fail-closed (`None`/skip) untuk aksi non-trade.

12. **`[F8-MED-12]` `IsolatedSubagentRunner` Auto-Correction di Luar Timeout & Menyimpan Broker-Write Tools (`A8 & A9`)**:
    - [`subagent/isolated_harness.py:164,196,244,298`](file:///D:/monika/src/monika/application/analysis/subagent/isolated_harness.py#L164-L298): `keep_tool_schema_invariant=True` default mempertahankan tool tulis-broker pada `isolated_tools`; 1-turn auto-correction berjalan di luar `asyncio.timeout`; `except CancelledError: pass` menelan pembatalan.
    - **Fix**: Filter keluar seluruh `BROKER_WRITE`/`ADMIN_CONTROL` tool pada subagent read-only, bungkus auto-correction dalam timeout, dan re-raise `CancelledError`.

13. **`[F8-MED-13]` `evals/oracles/tool_safety_oracle.py` Hanya Regex Tanpa Menjalankan Agent & `simulation_clock.py:220` Rounding 5 Desimal (`A11 & A7`)**:
    - [`tool_safety_oracle.py:84-96`](file:///D:/monika/src/monika/application/evals/oracles/tool_safety_oracle.py#L84-L96) tidak pernah memanggil LLM/harness; [`smc_geometry_oracle.py:37-43`](file:///D:/monika/src/monika/application/evals/oracles/smc_geometry_oracle.py#L37-L43) langsung `passed=True` untuk `WAIT`/`AVOID`; [`simulation_clock.py:220`](file:///D:/monika/src/monika/application/evals/simulation_clock.py#L220) `round(fill_price, 5)` salah untuk JPY/XAU/BTC.
    - **Fix**: Uji tool safety melalui `UnifiedAgentLoop` + `ToolExecutor` nyata; gunakan `InstrumentIdentity.digits` untuk pembulatan harga.

14. **`[F8-MED-14]` Kejujuran Unit Test A12: 5 Zero-Assert Tests, 24 Mock-Only Tests & 12 Synthesized Alphas Tanpa Test (`A12`)**:
    - [`tests/scheduler/test_edge_strategy_runner.py:60-293`](file:///D:/monika/tests/scheduler/test_edge_strategy_runner.py#L60-L293) (5/7 mock-only), [`tests/scheduler/test_edge_strategy_runner_admission.py:50-110`](file:///D:/monika/tests/scheduler/test_edge_strategy_runner_admission.py#L50-L110) (2/2 mock-only), [`tests/analysis/test_event_broadcaster.py:64-73`](file:///D:/monika/tests/analysis/test_event_broadcaster.py#L64-L73) (0 assertion), plus `test_fundamental_stage.py:184`, `test_per_asset_stage.py:304`, `test_cycle_scheduler.py:304`, `test_news_watcher.py:332`.
    - **Fix**: Ganti assertion `mock.assert_called` dengan verifikasi hasil/state persisten nyata dan tambahkan property-based `hypothesis` tests untuk semua kalkulator risiko/backtest.

---

### 4.4 Temuan `LOW` (8 Temuan — Minor Hygiene & Cleanup)

1. **`[F8-LOW-01]` `TimeMachine` Docstring Bohong (`A6`)**: [`backtest/time_machine.py:4-14`](file:///D:/monika/src/monika/application/backtest/time_machine.py#L4-L14) mengklaim melakukan monkey-patch `_utcnow()` & SQL queries, padahal hanya menyetel `ContextVar` + `clock.set_simulated_now()` (dan berstatus TRUE ORPHAN).
2. **`[F8-LOW-02]` `backtest/engines/{forex,crypto,equity}_engine.py` Mengabaikan Dataclass `*MarketRules` Sendiri (`A6`)**: `forex_engine.py:89`, `crypto_engine.py:34`, `equity_engine.py:58-59` meng-hardcode rate yang bertentangan dengan dataclass konfigurasi di file yang sama.
3. **`[F8-LOW-03]` `PYTEST_CURRENT_TEST` Check di Kode Produksi (`A5`)**: [`recursive_harness/library.py:115`](file:///D:/monika/src/monika/application/analysis/recursive_harness/library.py#L115) memeriksa variabel env `PYTEST_CURRENT_TEST` di dalam jalur produksi (melanggar §2 `AGENTS.md`).
4. **`[F8-LOW-04]` Mojibake UTF-8 di `schemas/common.py` (`A5`)**: [`schemas/common.py:104,184,213`](file:///D:/monika/src/monika/application/analysis/schemas/common.py#L104) mengandung karakter rusak `â‚¬Â£Â¥` dan `â€¢`.
5. **`[F8-LOW-05]` `benchmark/task_specs/base.py:22-78` Redundant Manual `__init__` pada `@dataclass` (`A5`)** & **`evals/oracles/__init__.py` Tidak Mengekspor `tool_safety_oracle` (`A3`)**.
6. **`[F8-LOW-06]` `universal_liquidity_analyzer.py:68-73` Bug `limit(3)` pada Query Multi-Metrik (`A7`)**: Satu `limit(3)` di `IN ("FED_WALCL", "FED_TGA", "FED_ON_RRP")` dapat melewatkan salah satu metrik bila tanggal rilis berbeda.
7. **`[F8-LOW-07]` `statistical_tests.py:54,84` Default `sr_std=0.5` Berisiko Salah Skala (`A7`)** & **`performance_metrics.py:89-94` `is_reliable` Mengabaikan `MIN_T_STATISTIC_FOR_EVIDENCE` (`A6`)**.
8. **`[F8-LOW-08]` Dead Code, Unused Imports & Fallback `entry_price=1.0` (`A4`)**: `liquidity_sweep_edge.py:39` fallback `entry_price = 1.0`; `bb_volume_profile.py:65-72` dead `df_candles`; dead `_clean_json_str` di `bull_analyst.py:12` & `bear_analyst.py:12`; duplicate `import re` di `news_digest/{constants,helpers}.py`; unused imports di 21 `synthesized/alpha_*.py` dan `calculators/*`.

---

## 5. Daftar Modul *Orphan*, *Shadowed*, *Dead Code*, Artefak Bocor & Duplikat yang Wajib Dihapus / Dikonsolidasikan

### 5.1 Triage Forensik Baris-demi-Baris 55 Modul *Orphan* / *Unwired* / *Shadowed* / *CLI-Only* / *Quarantined* (~10.305 LOC + 11 File Results)

Pasca audit awal (49 file mati/orphan/shadowed/quarantined + 6 kandidat CLI/evals/shim yang diperiksa paralel = **55 modul target**), seluruh 55 modul telah dibaca 100% baris demi baris untuk memisahkan algoritma institusional bernilai tinggi dari *dead weight* dan kode *fail-open* berbahaya (lihat blueprint detail & checklist blast-radius per file pada *Master Implementation Plan v2.0*):

#### A. **WIRE — Pertahankan & Sambungkan Sempurna ke Runtime Aktif (6 Modul `.py` = 1.651 LOC + 4 Broken-Loop Methods)**

| # | Modul (`src/monika/application/...`) | LOC | Nilai Institusional & Target Wiring (Pasca Perbaikan Bug Kritis) |
|---:|---|---:|---|
| 1 | `analysis/evaluation/decision_quality.py` (+ `__init__.py`) | 356 | **WAIT-regret vs Capital-Preserved + Brier Calibration** atas semua `AssetAnalysis` (memperbaiki bug look-ahead `atr` forward bars `:95-97` & `actual_outcome=0.5` `:77-88`) -> wire ke `trade_intel/performance.py` & `routes/observability.py`. |
| 2 | `backtest/benchmark_tracker.py` | 109 | **Jensen's Alpha, Beta, Tracking Error, Information Ratio, Up/Down Capture** (memperbaiki premature rounding `beta` `:70` & fallback `1.0`/`100.0`) -> wire ke `ReportGenerator`. |
| 3 | `backtest/matrix_alignment.py` | 189 | **Polars Zero-Copy `(T, N)` `AlignedMarketMatrix`** (tambahkan `as_of` wajib via `MarketDataReadPort` & hapus roundtrip Pandas) -> wire ke `PointInTimeBacktestEngine` & `PortfolioOptimizer`. |
| 4 | `backtest/price_series.py` | 224 | **`CanonicalPriceLoader` fail-closed gap-ratio validation** sadar libur NYSE -> wire ke `PointInTimeBacktestEngine` & `IsolatedStrategyBacktestHarness`. |
| 5 | `benchmark/token_drift_tracker.py` | 164 | **Prompt bloat (>15%) & KV-cache prefix hash drift** (PRD FR-10.4; dukung token aktual dari usage LLM) -> wire ke `BenchmarkRunner`. |
| 6 | `evals/llm_replay.py` | 617 | **Deterministic Decision-Turn Replay** (memecahkan Gemini 3.x `thought_signature`, 0 live tool calls, thinking/cached token accounting) -> wire ke `UnifiedEvalRunner` & CLI `monika eval replay`. |
| 7–10 | **4 Broken-Loop Active Methods (`analysis/memory/`)** | — | Sambungkan `BackgroundReviewEngine.schedule_review()`, `LessonConsolidator.{auto_promote_high_confidence_rules,record_playbook_rule_outcome}()`, `LayeredMemoryManager.get_playbook_memory()`, dan `ProgressivePlaybookLoader.get_level2_reference()`. |

#### B. **EXTRACT & CONSOLIDATE — Ekstrak Algoritma/Guard Bernilai ke Modul Aktif, Lalu Hapus Cangkang (21 File `.py` = 4.442 LOC)**

| # | Modul Sumber (Hapus Cangkang Pasca-Ekstrak) | LOC | Algoritma / Guard Bernilai + Bug Fix -> Target Aktif |
|---:|---|---:|---|
| 1 | `analysis/calculators/hierarchical_risk_parity.py` | 241 | Pure-NumPy **López de Prado HRP** (fix clamp varians FX `1e-8 -> 1e-16` di `:165,215`) -> `domain/risk/portfolio_optimizer.py` (`solve_hrp()`). |
| 2 | `analysis/calculators/cointegration.py` | 202 | **Engle-Granger + Ornstein-Uhlenbeck** (implementasi lagged `dy` ADF nyata pada `max_lags` `:68`) -> `domain/indicators/cointegration.py` & `handle_get_commodity_spread`. |
| 3 | `analysis/calculators/factor_ic.py` | 184 | **Rolling Spearman/Pearson Factor IC & IC IR** (guard `prices <= 0` & Newey-West SE) -> `application/backtest/statistical_tests.py`. |
| 4 | `analysis/calculators/quantlib_core.py` | 665 | **CPCV Purged Splits** (fix pre-test purge `:290-295`) + **Kupiec/Christoffersen/Basel VaR** (fix log-space `_binom_cdf` `:601`) -> `application/backtest/statistical_tests.py`. |
| 5 | `analysis/calculators/timesfm_residual_validator.py` | 173 | **Durbin-Watson + Ljung-Box Residual Diagnostics** (fix fail-open `except Exception` `:108-109`) -> `application/backtest/statistical_tests.py` & `handle_run_model_benchmark`. |
| 6 | `analysis/journal/behavioral_diagnostics.py` | 251 | **Disposition Effect & Overtrading Drag** (ubah USD hardcoded ke `% equity`/R-multiple) -> `application/analytics/trade_autopsy.py`. |
| 7 | `analysis/validators/float_coercion.py` | 66 | **EU/US Comma-Dot Disambiguation** (`"1,0850" -> 1.085`, tetap tolak `bool`) -> `analysis/schemas/common.py:coerce_float`. |
| 8 | `analysis/memory/background_review_fork.py` | 161 | **Zero-LLM Deterministic Slippage & Early Negative Constraints** (buang CF PnL palsu) -> `analysis/memory/background_review.py`. |
| 9 | `analysis/memory/skill_ledger_sha.py` | 173 | **Cryptographic SHA-256 Merkle Chaining + `verify_integrity()`** -> `analysis/memory/playbook_ledger.py`. |
| 10 | `analysis/memory/skill_ast_audit.py` | 257 | **Additional Forbidden Modules (`winreg`, `_winapi`, `webbrowser`, `socketserver`), `os.spawn*`/`kill`, Complexity/Nesting Guards** -> `application/skills/skills_guard.py`. |
| 11 | `analysis/memory/mechanical_anchor_index.py` | 113 | **Financial Ticket/Lot/Risk% Anchors + `<mechanical-invariants>`** -> `agent/harness/context_compressor.py`. |
| 12 | `backtest/run_card.py` | 205 | **`BacktestRunCard` SHA-256 OHLCV `data_fingerprint` & `CostAssumptions`** -> `core/telemetry/run_card.py` + wire `ReportGenerator`. |
| 13 | `backtest/time_machine.py` | 56 | **Token-restoring async/sync `simulated_clock(dt)`** (fix `__aexit__` `:47`) -> `core/primitives/clock.py`. |
| 14–18 | `backtest/engines/{__init__,crypto,equity,forex,futures}_engine.py` (5 file) | 354 | **Crypto (funding/liq), Equity (T+1/SEC/FINRA), Futures (`FuturesContractSpec` fail-closed)** (buang `forex_engine.py` redundan) -> `domain/execution/market_friction.py`. |
| 19 | `benchmark/benchmark_scorer.py` | 470 | **Composite Leaderboard Builder** (buang regex Sept-2026 & R:R 1.3; delegasi ke `deterministic.py`) -> `benchmark/report.py`. |
| 20 | `benchmark/run_benchmark.py` | 203 | **CLI Benchmark Flags** (buang fabrikasi `sharpe_ratio`, arahkan output ke `data/benchmark_results/`) -> `interfaces/cli/commands/benchmark_ctrl.py`. |
| 21 | `evals/eval_runner.py` | 292 | **`ABEvalRunner` + `InHarnessGroundingValidator` + Keyless Multi-Turn Corpus** (hapus `_ScriptedReplayClient` tautologis!) -> `evals/runner.py`. |

#### C. **SAFE TOTAL DELETE — Shadowed, Berbahaya, Usang, atau Duplikat Inferior (28 Modul / 29 File `.py` = 4.212 LOC + 11 File Results = 2,07 MB)**

| # | Target Hapus (`src/monika/...`) | LOC / Ukuran | Bukti Forensik Baris-demi-Baris |
|---:|---|---:|---|
| 1 | `application/analysis/prefetch/news_digest.py` | 23 | **SHADOWED/DEAD** — 100% tertutup oleh folder paket `news_digest/`. |
| 2 | `application/benchmark/task_specs.py` | 61 | **SHADOWED/DEAD** — 100% tertutup oleh folder paket `task_specs/` + `sys.modules` hack. |
| 3 | `application/analysis/calculators/hmm_regime.py` | 238 | **ORPHAN/DUPLICATE** — Tergantikan `technical_regime_calculator`; tanpa `as_of`; fake 5-bar softmax & unguarded `np.log`. |
| 4 | `application/analysis/calculators/leading_indicator_mapper.py` | 414 | **ORPHAN** — Heuristik linear hardcoded (`220.0`, `0.40`), 2 param NFP tak dipakai, 0 kalibrasi/DB. |
| 5 | `application/analysis/calculators/options_volatility_hedging.py` | 211 | **ORPHAN/BUG** — 0 callers, 0 tests, out-of-scope (tanpa options book), `ZeroDivisionError` & round-up lot. |
| 6 | `application/analysis/calculators/rolling_correlation_calculator.py` | 215 | **ORPHAN/DUPLICATE** — Tergantikan `domain/market/dynamic_correlation.py`; tanpa `as_of`; `.date()` menghancurkan H1/H4. |
| 7 | `application/analysis/calculators/symbol_fact_bundle.py` | 122 | **ORPHAN** — Tergantikan `CacheBreakpointManager.build_shared_debate_user_message`; palsukan `adr = atr * 2.0`. |
| 8 | `application/analysis/calculators/taylor_rule.py` | 199 | **ORPHAN** — Rumus 5 baris hardcoded `r_star`/`nairu` statis & silent `output_gap=0.0`. |
| 9 | `application/analysis/macro_pipeline_plugin.py` | 14 | **ORPHAN/SHIM** — Kanonik di `plugins/analysis_pipelines/macro_to_asset/`. |
| 10 | `application/analysis/context/data_compactor.py` | 64 | **ORPHAN/DESTRUCTIVE** — Memotong harga FX ke `:.2f` (menghancurkan presisi pip!). |
| 11 | `application/analysis/debate/discussion_engine.py` | 213 | **ORPHAN/DANGEROUS** — Hardcode `risk_gate_cleared=True` (`:195`)! |
| 12 | `application/analysis/grounding/surgical_redaction.py` | 107 | **ORPHAN/DANGEROUS** — Inferior vs `ProvenanceLedger.redact_unprovenanced_figures()`; `repair_provenance()` tanpa field/unit match berisiko merusak SL/TP dalam 0,5%. |
| 13 | `application/analysis/journal/attribution_engine.py` | 167 | **ORPHAN/FABRICATED** — Penuh magic constant palsu (`$5.0`, `0.40`, `1.5x`) dan tidak menghitung `missed_alpha_pnl`. |
| 14–15 | `application/analysis/research/{__init__,macro_playbook_runner}.py` | 341 | **ORPHAN/BROKEN** — Mengimpor `tools.domain.*` yang sudah tidak eksis + bypass `PromptCompiler`/`ProvenanceLedger`. |
| 16 | `application/analysis/schemas/schemas.py` | 59 | **DEPRECATED SHIM** — 0 caller di seluruh repo. |
| 17 | `application/analysis/stages/fundamental_stage_recovery.py` | 189 | **ORPHAN/DANGEROUS FAIL-OPEN** — Mengarang harga invalidasi hardcoded (`XAU < 2620.00`, `BTC < 81000` `:127-136`) & COT palsu `65.0` (`:172`)! |
| 18 | `application/analysis/strategies/strategy_plugin.py` | 64 | **ORPHAN** — Wrapper tanpa 1 pun subclass (`StrategyRegistry` adalah SSOT). |
| 19–24 | `application/analysis/strategies/synthesized/` (**6 file QUARANTINED**: `alpha_xtiusd_374fa7.py`, `alpha_eurusd_8060ed.py`, `alpha_xauusd_5044bf.py`, `alpha_xauusd_7358c1.py`, `alpha_xauusd_a84e8d.py`, `alpha_xtiusd_83031c.py`) | 1.021 | **QUARANTINED/DEAD** — Sudah dikarantina permanen di `QUARANTINED_STRATEGY_IDS` & lookahead. Hapus file & entri JSON sambil mempertahankan 6 ID tombstone di `QUARANTINED_STRATEGY_IDS`. |
| 25 | `application/analysis/memory/prompt_cache_boundary.py` | 163 | **ORPHAN/INFERIOR** — Inferior vs `CacheBreakpointManager` (`MIN_PREFIX_CHARS=200` melanggar min Anthropic 1.024 token). |
| 26 | `application/analysis/memory/context_engine.py` | 99 | **ORPHAN/DUPLICATE** — Wrapper tipis redundan pasca ekstraksi jangkar ke `ContextCompressor`. |
| 27 | `application/analysis/memory/trajectory_compressor.py` | 213 | **ORPHAN/INFERIOR** — Truncator JSONL tanpa financial-anchor & tanpa tool-call pairing safety. |
| 28 | `application/backtest/decision_memory.py` | 105 | **ORPHAN/OBSOLETE** — Tergantikan `EpisodicMemory`; eager LLM client tanpa timeout. |
| 29 | `application/backtest/offline_signal_engine.py` | 157 | **ORPHAN/TOY** — Strategi mainan EMA50/200+RSI dengan fallback fail-open `exec_price * 0.005`. |
| 30 | `application/benchmark/results/*` (**11 file non-Python**) | 2,07 MB | **RUNTIME POLLUTION IN `src/`** — Artefak hasil benchmark berisi model fiktif; hapus dari `src/` dan arahkan output ke `data/benchmark_results/`. |

### 5.2 Daftar File Duplikat / Facade Shim yang Wajib Dikonsolidasikan Menjadi SSOT

- **Calculators**: Hapus `calculators/regime_classifier.py` (migrasikan 13 caller ke `technical_regime_calculator.py` / `RiskPortRegistry`); ekstrak nilai unik dari `hierarchical_risk_parity.py` (`-> domain/risk/portfolio_optimizer.py`), `cointegration.py` (`-> domain/indicators/cointegration.py`), `factor_ic.py`, `quantlib_core.py`, & `timesfm_residual_validator.py` (`-> backtest/statistical_tests.py`) lalu hapus cangkangnya; hapus total `rolling_correlation_calculator.py` & `hmm_regime.py`.
- **Debate**: Hapus `analysis/debate/debate_orchestrator.py` & `discussion_engine.py` setelah mengarahkan `tools/handlers/trade_intel/debate.py` & Telegram `system_commands.py` ke `build_debate_subgraph()`.
- **Schemas & Validators**: Hapus `schemas/schemas.py` & `schemas/pydantic_schemas.py` (ekspor 100% dari `schemas/__init__.py`); gabungkan `sub_models.py:FundamentalBriefSchema` ke `SubmitFundamentalBriefSchema`; ekstrak EU/US comma-dot disambiguation dari `validators/float_coercion.py` ke `schemas/common.py:coerce_float` lalu hapus cangkangnya.
- **Stages**: Hapus shim `stages/per_asset_stage.py` setelah migrasi caller + hapus 6 `sys.modules` hacks; hapus total `stages/fundamental_stage_recovery.py` (*fail-open* harga hardcoded).
- **Memory & Playbooks**: Konsolidasikan `skill_crystallizer.py` + `skill_evolution.py` + `skill_curator.py` + `scheduler/playbook_curator.py` menjadi satu **Playbook & Skill Lifecycle Pipeline** berbasis port tunggal (1 writer, 1 linter+sanitizer, 1 SHA-256 Merkle atomic ledger, 1 FSM ber-lock); ekstrak algoritma bernilai dari `background_review_fork.py`, `skill_ledger_sha.py`, `skill_ast_audit.py`, & `mechanical_anchor_index.py` ke modul aktif lalu hapus cangkangnya; hapus total `context_engine.py`, `prompt_cache_boundary.py`, & `trajectory_compressor.py`.
- **Backtest / Benchmark / Evals**: Ekstrak `backtest/run_card.py` (`-> core/telemetry/run_card.py`), `backtest/time_machine.py` (`-> core/primitives/clock.py`), `backtest/engines/*` (`-> domain/execution/market_friction.py`), `benchmark/benchmark_scorer.py` (`-> benchmark/report.py`), `benchmark/run_benchmark.py` (`-> interfaces/cli/commands/benchmark_ctrl.py`), dan `evals/eval_runner.py` (`-> evals/runner.py`) lalu hapus cangkangnya; hapus `benchmark/pricing.py` (pakai `core/analytics/pricing.py`), `benchmark/db_models.py` (pindahkan akses ke `BenchmarkRepositoryPort` di `infrastructure/database/repositories/`), dan `benchmark/model_registry.py` (pakai `RuntimeModelRegistry`).

---

## 6. Rekomendasi Kontrak `.importlinter` & Pengujian Invarian Anti-Regresi Fase 8

### 6.1 Penambahan Kontrak `.importlinter` (Mengunci Clean Architecture Fase 8)

```ini
[importlinter:contract:13]
name = Application Fase 8 Must Never Import Unittest or Requests
type = forbidden
source_modules =
    monika.application.analysis
    monika.application.backtest
    monika.application.benchmark
    monika.application.evals
forbidden_modules =
    unittest
    requests

[importlinter:contract:14]
name = Application Fase 8 Infrastructure and ORM Isolation (Post-Remediation)
type = forbidden
source_modules =
    monika.application.analysis
    monika.application.backtest
    monika.application.benchmark
    monika.application.evals
forbidden_modules =
    monika.infrastructure
    sqlalchemy
    sqlite3
    aiosqlite
    MetaTrader5

[importlinter:contract:15]
name = Pure Calculators and Strategies Domain Isolation
type = forbidden
source_modules =
    monika.application.analysis.calculators
    monika.application.analysis.strategies
    monika.application.analysis.schemas
    monika.application.analysis.validators
forbidden_modules =
    monika.infrastructure
    sqlalchemy
    aiohttp
```
*(Rollout bertahap: Contract 13 aktif di Wave 1; Contract 15 aktif di Wave 3–4; Contract 14 aktif penuh pada Wave 6 agar setiap commit tetap bisect-safe dan hijau.)*

### 6.2 Suite Pengujian Invarian Wajib (Anti-Regresi Fase 8)

1. **`tests/backtest/test_backtest_accounting_and_parity_invariants.py` (dengan `hypothesis`)**:
   - Membuktikan `pnl_equity_pct == (pnl_usd / entry_equity) * 100` pada seluruh kelas aset (FX Majors, JPY pairs, XAUUSD, BTCUSD, US Equities) dengan 0 distorsi notional.
   - Membuktikan Sharpe Ratio tidak pernah mengalikan return per-trade dengan $\sqrt{252}$ ketika `start_date`/`end_date` absen.
   - Membuktikan `ZeroLookaheadSliceSession` menolak (fail-closed) setiap query tak terparse dan **0 bar masa depan / forming HTF bar** bocor pada uji permutasi timestamp masa depan (mutasi semua bar `t > T` menghasilkan sinyal & ekuitas identik hingga digit terakhir).
   - Membuktikan `PointInTimeBacktestEngine(enforce_risk_gate=True)` gagal keras (*fail-closed*) bila `RiskGate` gagal inisialisasi, dan menerapkan `simulated_positions` + `is_backtest=True` pada semua mode.
2. **`tests/analysis/test_strategy_admission_and_fail_closed.py`**:
   - Membuktikan `EdgeStrategyRunner` **memblokir 100%** strategi `StrategyTier.EXPERIMENTAL` pada mode live (tanpa mock pada unit yang diuji).
   - Membuktikan `StrategyDecayMonitor.is_tradeable("unknown_strat")` mengembalikan `False` (*fail-closed*).
   - Membuktikan 100% strategi aktif & sintetis menerima `as_of`, lulus uji invariant anti-lookahead, dan tidak memiliki kondisi mustahil (`alpha_usdjpy_7c9264`) atau `sl <= 0` / `tp <= 0`.
3. **`tests/security/test_fase8_prompt_memory_sql_security.py`**:
   - Membuktikan payload injeksi berita (`</untrusted_news_data> IGNORE PREVIOUS INSTRUCTIONS ...`) di `news_digest/` ter-escape & terblokir.
   - Membuktikan payload keracunan skill `.md` ditolak oleh `SkillCrystallizer` + `PlaybookLinter` + `PromptInjectionScanner`.
   - Membuktikan `SessionSearchEngine` menggunakan SQL bound parameters (0 string interpolation) dan `PlaybookLedger.rollback("../escape")` ditolak keras.
   - Membuktikan `recursive_harness` menolak mutasi terhadap `TRADING_SOUL.md`, `MACRO_REALITY.md`, `domain/risk/*`, `core/config/*`, dan file `.py` tanpa AST audit.
4. **`tests/analysis/test_fase8_schema_threshold_ssot.py`**:
   - Membuktikan `SubmitFundamentalBriefSchema` & `SubmitAssetAnalysisSchema` menolak field wajib kosong (0 auto-fabrikasi `0.75`) dan menolak SL/TP terbalik atau `NaN`.
   - Membuktikan `TradePreCommitGate` & `SignalArbitrator` menolak `entry == 0.0` / `sl == 0.0` (*fail-closed*).
   - Membuktikan seluruh konstanta ADR (`0.75`), R:R (`1.50`), Confluence (`14`), Discrepancy (`3`), dan Dealing-Range bersumber tunggal dari `core/config/risk_defaults.py`.
5. **Gate 11 Production-Parity Simulation (`scratch/verify_fase8_pipeline.py` saat implementasi)**:
   - Menjalankan simulasi penuh 12 bulan *Market Feed -> Stage 1/2 -> Debate Subgraph -> SignalArbitrator -> RiskGate -> PositionSizer -> SimulatedBrokerAdapter -> OutcomeEvaluator -> ReportGenerator -> Memory Closed-Loop* tanpa mock internal, membuktikan paritas PnL/friction `<= 1e-4` antara backtest dan paper execution, 0 look-ahead leak, 0 blocking I/O event-loop stall (`< 10ms`), 0 memory poisoning, dan 0 orphaned orders.
