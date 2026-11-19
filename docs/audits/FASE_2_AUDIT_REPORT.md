# Laporan Audit Arsitektur Forensik — FASE 2

> **Target Audit**: Mechanical Fortress, Domain `RiskGate` & Evaluators, Position Sizing, Domain Entities, Domain Ports, Execution Domain, Market Domain, Macro Regime & Harness Models (`src/monika/domain/` Non-`indicators/`)
> **Tanggal Audit**: 2026-11-19
> **Baseline Git Commit / Mode**: `af9193e8` — Read-Only Forensic Audit (`src/`, `config/`, dan `tests/` tidak dimodifikasi)
> **Standar Acuan**: `.audit_10_fase.md` (Bagian 3, 4.2, 6), `.prompt_audit_10_fase.md` (8 Hukum Besi), `PRD.md` (khususnya FR-4), `ADR-002`, `OVERVIEW.md`, `.importlinter`

---

## 1. Ringkasan Eksekutif & Skor Kesehatan Arsitektur Fase 2

### 1.1 Penilaian Jujur untuk Pemilik (*Plain-Language Executive Verdict*)

Di atas kertas (`PRD.md` FR-4, `ADR-002`, `OVERVIEW.md`), lapisan `src/monika/domain/` — khususnya **Mechanical Fortress (`RiskGate`, `PositionSizer`, `EvidenceFirstVerifier`, `Invariants`)** — diklaim sebagai *"benteng matematis murni, bebas database/jaringan, tidak bisa dilewati (unbypassable), selalu fail-closed, dengan 35+ aturan deterministik"*. Gerbang statis pun melapor serba hijau: `lint-imports.exe` mengatakan **"Domain Layer Boundary KEPT (5 kept, 0 broken)"**, `ruff check` lulus tanpa error, dan `pyright` melapor **0 errors, 0 warnings**.

Namun pemeriksaan forensik baris demi baris terhadap **seluruh 71 file (18.127 LOC)** plus **16 uji bukti langsung (*live read-only PoC*)** pada HEAD `af9193e8` membuktikan bahwa **klaim "Benteng Mekanis Murni & Fail-Closed" di Fase 2 saat ini CACAT PARAH dan BERBAHAYA bagi modal nyata**:

1. **Kemurnian *Domain Layer* adalah Ilusi (*Linter Evasion* & Penyelundupan ORM)**:
   - Meskipun `.importlinter` melarang `monika.domain -> monika.infrastructure`, kode produksi di `domain/` secara terang-terangan **menyelundupkan impor infrastruktur via `importlib.import_module()` sebanyak 5 kali** ([risk_gate.py](file:///D:/monika/src/monika/domain/risk/risk_gate.py#L397) `#L397, #L424, #L868, #L889` ke `monika.infrastructure.database.db`; [playbook_screener.py](file:///D:/monika/src/monika/domain/market/playbook_screener.py#L212) `#L212` ke `monika.infrastructure.storage.playbook_catalog_repository`).
   - Lebih parah lagi, terdapat **34 impor langsung `from sqlalchemy import ...`** dan **154 operasi kueri SQL/ORM** tersebar di **8 file `domain/`** (`risk_gate.py`, keempat file `evaluators/*.py`, `portfolio_correlation_gate.py`, `dynamic_correlation.py`, `usd_strength_proxy.py`), dibantu oleh mekanisme penyuntikan variabel global **`bind_module_models()`** di [models_resolver.py](file:///D:/monika/src/monika/domain/models_resolver.py#L36-L52) yang menaruh 14 kelas SQLAlchemy ORM langsung ke `globals()` milik modul domain.
   - Ironisnya, `SqlAlchemyRiskRepository` ([risk_repository.py](file:///D:/monika/src/monika/infrastructure/database/repositories/risk_repository.py#L43)) sudah mengimplementasikan 17 method `RiskDataProviderProtocol` dan didaftarkan di `bootstrap.py:405`, namun **`RiskGate.data_provider()` ([risk_gate.py](file:///D:/monika/src/monika/domain/risk/risk_gate.py#L232-L238)) memiliki 0 pemanggil di seluruh `RiskGate` dan ke-4 evaluator mixin-nya!** Refactoring berhenti di tengah jalan.
2. **Lubang *Fail-Open* & Bypass Fatal di Jantung Mechanical Fortress (Terbukti Secara Empiris pada HEAD `af9193e8`)**:
   - **Bypass Total Seluruh 35 Cek `RiskGate` (termasuk Kill-Switch & Ekuitas $0)**: Di [risk_gate.py](file:///D:/monika/src/monika/domain/risk/risk_gate.py#L492-L505), *Asymmetric Exit Pass-Through* meloloskan order **opening `direction="BUY"`** jika atribut `analysis.action` bernilai `"close"` / `"exit"` / `"flatten"`! Terbukti (`PROOF 10`): order `BUY` pada akun dengan `equity=0.0` langsung mendapat `approved=True, checks_passed=['asymmetric_exit_pass_through']`.
   - **Position Sizing Meloloskan Stop-Loss & Take-Profit Terbalik saat `direction="BUY"` (Huruf Kapital)**: [position_sizing.py](file:///D:/monika/src/monika/domain/risk/position_sizing.py#L637-L646) dan `#L1054-L1063` membandingkan `direction == "buy"` secara *case-sensitive* tanpa `.lower()`. Padahal `TradeProposal`, `OrderEntity`, `OrderCreator`, dan `PlaybookScreener` memakai `"BUY"`/`"SELL"` kapital! Terbukti (`PROOF 1`): `PositionSizer.calculate(direction="BUY", entry=1.10, sl=1.12, tp=1.05)` mengembalikan **`is_valid=True, recommended_lots=0.05`**.
   - **Ledakan Lot Maksimum (100 Lot!) saat `ATR = NaN`**: [position_sizing.py](file:///D:/monika/src/monika/domain/risk/position_sizing.py#L1478) mengganti `avg_atr=NaN` dengan `1e-6`, sehingga pembagian `risk_usd / (1.5e-6 * value_per_unit)` meledak dan dibatasi ke `max_lot = 100.0` (`PROOF 2`: `lots=100.0` dari input `NaN`!).
   - **"Zero-Trust" Verifier Meloloskan TP Terbalik & Menganggap Order Hilang di Broker Sebagai `verified=True`**: [verification_engine.py](file:///D:/monika/src/monika/domain/execution/verification_engine.py#L162-L177) hanya menghitung `abs(tp - entry)` tanpa mengecek arah TP (`PROOF 5`: `BUY` dengan `TP < Entry` lulus 100%). Di [verification_engine.py](file:///D:/monika/src/monika/domain/execution/verification_engine.py#L320-L361), jika tiket **tidak ditemukan di buku broker** (`matched is None`), tidak ada cabang `else`, sehingga `post_execution_reconciliation()` mengembalikan **`verified=True, issues=[]`** (`PROOF 6`)!
   - **Invarian Risiko Meloloskan Order Tanpa Stop-Loss (`stop_loss=0.0`)**: [risk_gate_invariant.py](file:///D:/monika/src/monika/domain/risk/invariants/risk_gate_invariant.py#L58-L71) memakai rantai `or` sehingga `stop_loss=0.0` berubah menjadi `None`, lalu `if entry is not None and sl is not None:` melompati seluruh pemeriksaan geometri & R:R (`PROOF 7`).
   - **Cek Spread Maksimum Dibypass oleh *Short-Circuit* Relatif 0,05%**: [execution_checks.py](file:///D:/monika/src/monika/domain/risk/evaluators/execution_checks.py#L472-L481) langsung mengembalikan `(True, "ok")` jika `spread_pct <= 0.0005` **sebelum** mengecek batas `max_spread_points` milik pengguna (`PROOF 11`: spread 45 poin pada EURUSD melenggang lolos meski batas pengguna = 10 poin!).
   - **Cek Losing Streak Live Trading Salah Tabel**: [execution_checks.py](file:///D:/monika/src/monika/domain/risk/evaluators/execution_checks.py#L103-L130) hanya mengkueri `PaperTradeRecord` bahkan dalam **live trading**, sehingga 10 kekalahan live beruntun terbaca sebagai `consecutive_losses = 0`.
   - **Cek VIX Live Trading Gagal *Fail-Closed* karena Jalur Konfigurasi Salah & Stale Fallback**: [market_checks.py](file:///D:/monika/src/monika/domain/risk/evaluators/market_checks.py#L108) membaca `settings["paper_trading"]` (bukan `self._resolve_is_paper()`), dan saat data VIX basi (>3 hari), ia memaksa `vix_close = 25.0 < pause(30.0)` sehingga **selalu lolos**.
   - **Korelasi & Portfolio Optimizer Rusak Secara Matematis**: `PortfolioOptimizer.solve_turnover_aware()` ([portfolio_optimizer.py](file:///D:/monika/src/monika/domain/risk/portfolio_optimizer.py#L402-L405)) menimpa `adjusted_caps[grp] = max(cap, sum(asset_bounds))` yang **menghancurkan seluruh batas sektor** (`PROOF 4`: batas `USD_MAJORS=0.40` menghasilkan bobot `0.5997`); `DynamicCorrelationMatrix` ([correlation_matrix.py](file:///D:/monika/src/monika/domain/risk/correlation_matrix.py#L119)) menghitung pasangan *hedged* (pengurang risiko) sebagai kepadatan kontagion (`PROOF 15`); `check_correlation_exposure` ([portfolio_checks.py](file:///D:/monika/src/monika/domain/risk/evaluators/portfolio_checks.py#L573)) membandingkan `direction == pos_dir` secara *case-sensitive* sehingga `"BUY"` vs `"buy"` dianggap arah berlawanan (*hedged*!) (`PROOF 12`).
3. ***Split-Brain Wiring* & Fitur "Pajangan" yang Tidak Terhubung di Produksi**:
   - **`ModularRiskRegistry` Putus Total**: `PluginEngine` ([engine.py](file:///D:/monika/src/monika/application/plugins/engine/engine.py#L507)) mendaftarkan plugin risiko ke `ModularRiskRegistry.get_instance()`, tetapi `RiskGate.__init__` ([risk_gate.py](file:///D:/monika/src/monika/domain/risk/risk_gate.py#L230)) membuat **`ModularRiskRegistry()` kosong baru** (`PROOF 13: False`). Seluruh plugin aturan risiko eksternal (PRD FR-4.1 #34) **100% diabaikan**.
   - **`RiskGate` Diinstansiasi Terpisah di 19 Lokasi Produksi** (`bootstrap.py`, `execution_service.py`, `trading_service.py`, `dashboard/routes`, `telegram/handlers`, `cli/tui`, `chat/action_execution`), mayoritas **tanpa `mt5_client` dan tanpa `flash_crash_detector`** — menyebabkan status override TTL, korelasi, dan circuit breaker terbelah (*split-brain*).
   - **`CryptographicAuditLedger`** (dipromosikan di `PRD.md` FR-4.4), **`PortfolioOptimizer`** (dipromosikan di `PRD.md` FR-4.2 — hanya fungsi pembantu `get_asset_group` yang dipakai), **`StateFreezeGuard`**, **`domain/entities/snapshots.py`**, **`EventPublisherPort`**, **`harness_ports.py`**, **`domain/market/direction.py`**, dan **`domain/execution/base.py`** memiliki **0 pemanggil produksi nyata**.
4. **Suite Test Fase 2 Gagal di `main` & Memaksa Kode Produksi Mendeteksi `MagicMock`**:
   - Menjalankan `pytest tests/domain tests/risk tests/execution -q -m "not live and not network"` **GAGAL** (`1 failed, 551 passed, 2 warnings in 98.61s`) karena tes `test_hybrid_phase_ab_gates.py` bergantung pada jam dinding UTC nyata (23 UTC) tanpa injeksi `clock`.
   - Kode produksi di [position.py](file:///D:/monika/src/monika/domain/entities/position.py#L80-L101) dan [risk_gate.py](file:///D:/monika/src/monika/domain/risk/risk_gate.py#L415) `#L415, #L880` secara eksplisit memeriksa `MagicMock` / `unittest.mock` untuk mengakali tes mock — pelanggaran keras `AGENTS.md §2`.
   - `scripts/generate_ast_docs.py --check` juga **GAGAL** (drift pada `INDEX.md` & `STRUCTURE.md`) langsung pada HEAD `af9193e8`.

### 1.2 Metrik Kuantitatif Cakupan & Baseline Verifikasi

| Metrik Cakupan / Gerbang Verifikasi | Hasil Empiris Terukur (HEAD `af9193e8`) |
|---|---|
| Total File Python di Cakupan Fase 2 (`src/monika/domain/` non-`indicators/`) | **71 file Python** (59 modul non-`__init__`, 12 `__init__.py`), **18.127 LOC** (**100,00% dipindai AST & dibaca utuh via `read_file`**) |
| File Non-Python / Artefak Nyasar di Cakupan Fase 2 | **0 file** |
| Impor Langsung `domain -> {application, infrastructure, interfaces}` | **0** *(diakali lewat 5 `importlib` + 75 `resolve_model`/`bind_module_models` + 34 `sqlalchemy`)* |
| Penyelundupan `importlib.import_module` Keluar Domain | **5 panggilan** (`risk_gate.py` 4x ke `infrastructure.database.db`; `playbook_screener.py` 1x ke `infrastructure.storage.playbook_catalog_repository`) |
| Impor Pustaka Infrastruktur (`sqlalchemy`) di dalam `domain/` | **34 impor `sqlalchemy`** di **8 file domain** (**154 operasi SQL/ORM**) |
| God Files (`> 800 LOC`) di Fase 2 | **5 modul**: `position_sizing.py` (`1.707 LOC`), `risk_gate.py` (`1.539 LOC`), `playbook_screener.py` (`1.252 LOC`), `portfolio_checks.py` (`882 LOC`), `approval_hub.py` (`872 LOC`) |
| Blok `except Exception` / Bare `except` | **108 blok** di 31 file (tertinggi: `risk_gate.py` 21, `position_sizing.py` 14, `market_checks.py` 9) |
| Modul Non-`__init__` dengan **0 Direct Prod Callers** | **8 file** (`snapshots.py`, `execution/base.py`, `execution/state_machine.py`, `market/direction.py`, `ports/event_publisher.py`, `ports/harness_ports.py`, `crypto_audit_ledger.py`, `state_immutability_invariant.py`) + **1 kelas raksasa unwired** (`PortfolioOptimizer`) + **2 protokol orphan** (`InstrumentRegistryProtocol`, `ApprovalTransportProtocol`) |
| Modul Non-`__init__` dengan **0 Test Callers** | **3 file**: `entities/snapshots.py`, `entities/trade_trigger.py`, `market/usd_strength_proxy.py` |
| `venv\Scripts\lint-imports.exe` | `Analyzed 1788 files, 5345 dependencies. Contracts: 5 kept, 0 broken.` *(buta terhadap `importlib`, `sqlalchemy`, dan `bind_module_models`)* |
| `venv\Scripts\python.exe -m ruff check <71 file Fase 2>` | `All checks passed!` (exit code `0`) |
| `npx pyright <71 file Fase 2>` | `0 errors, 0 warnings, 0 informations` (exit code `0`) |
| `venv\Scripts\python.exe scripts/generate_ast_docs.py --check` | **GAGAL (exit code 1)**: `[DRIFT DETECTED] STRUCTURE.md` & `INDEX.md` out of sync |
| `pytest tests/domain tests/risk tests/execution -q -m "not live and not network"` | **GAGAL (exit code 1)**: **`1 failed, 551 passed, 2 warnings in 98.61s`** (`test_hybrid_phase_ab_gates.py:644 KeyError: 'EURUSD'` + `RuntimeWarning` unawaited coroutine di `position_sizing.py:477`) |

> **Catatan Rekonsiliasi Sub-Paket**: Total tepat **71 file (18.127 LOC)** identik dengan target `.audit_10_fase.md` Bagian 4.2.1. Terdapat selisih penulisan label sub-folder kecil di teks prompt pada `domain/risk/` (prompt menulis root 17 / evaluators 5 / invariants 4 = 28; sensus fisik disk: `domain/risk/` root **15** + `evaluators/` **6** + `instruments/` **2** + `invariants/` **5** = **28 file**, 10.891 LOC). Seluruh 71 file terinventarisasi dan terbaca 100%.

### 1.3 Skor Kesehatan Arsitektur Fase 2

| Kategori Evaluasi | Skor | Status | Justifikasi Empiris |
|---|---|---|---|
| **Kesehatan Keseluruhan Fase 2** | **34 / 100** | **CRITICAL / UNSAFE FOR LIVE CAPITAL** | Mechanical Fortress memiliki 16 bug finansial/fail-open terbukti secara empiris (`PROOF 1–16`), 34 impor `sqlalchemy` + 5 `importlib` evasion di domain, 19 instansiasi split-brain `RiskGate`, dan plugin risiko terputus total. |
| Kemurnian Layer & Dependency Inversion (`A1, A3`) | 18 / 100 | CRITICAL | 5 `importlib` evasion, 34 `sqlalchemy`, 75 `resolve_model`/`bind_module_models`, 5 modul disk I/O langsung, `RiskGate.data_provider()` 0 caller, 19 instansiasi `RiskGate(...)`, `ModularRiskRegistry` split-brain. |
| Integritas Mechanical Fortress & Presisi Finansial (`A7`) | 24 / 100 | CRITICAL RISK | Bypass exit pass-through pada BUY, `direction="BUY"` bypass SL/TP di `PositionSizer`, `NaN` ATR meledak 100 lot, TP terbalik & tiket hilang `verified=True`, `stop_loss=0` lolos invariant, `max_spread` bypassed, `PortfolioOptimizer` hancurkan group cap, `swap_mode=0` salah baca. |
| Konsolidasi, Duplikasi & Anti-Orphan (`A2, A4`) | 36 / 100 | HIGH SMELL | 6 definisi spesifikasi instrumen saling bertabrakan, 4 modul korelasi, 4+ regime classifier, 3 antarmuka broker, 2 lokasi ports, 600-LOC duplikasi `calculate` vs `calculate_with_session`, 8 file + 1 kelas utama + 2 protokol orphan. |
| Kebersihan Desain, Konkurensi & Memori (`A5, A8`) | 40 / 100 | HIGH RISK | 5 God Files (>800 LOC), 4 Mixin coupling implisit, 108 broad except, race condition double-SL di `ClientOrderEmulator` & `ApprovalHub`, unbounded memory growth di `ApprovalHub` & `RingBufferHub`, 0 `asyncio.timeout` pada 8+ panggilan broker. |
| Konfigurasi, Dokumen & Keamanan Kripto (`A6, A9, A10`) | 38 / 100 | HIGH DRIFT | Drift masif default YAML vs kode (`trading.timeframes` path salah, `macro_gate_exempt_strategies` diabaikan), unkeyed SHA-256 diklaim "tamper-proof anti-MITM", `BoundedMandate` tidak menandatangani `status` & dormant pasca-restart, mutasi/commit DB di dalam read-check. |
| Observabilitas & Kualitas Uji (`A11, A12`) | 44 / 100 | POOR | `get_current_risk_state` melaporkan USD sebagai `%`, `get_current_scorecard` selalu gagal `evidence_gate`, pytest `main` gagal karena jam dinding UTC, kode produksi memuat deteksi `MagicMock`. |

---

## 2. Tabel Inventaris Forensik 100% File (Ledger Bukti Baca & Scan — 71 File, 18.127 LOC)

Legenda kolom:
- `P(D/A)`: Production callers langsung di luar `__init__.py` (`direct`) / seluruh pemanggil `src/` termasuk `__init__.py` (`all`).
- `T/S`: Pemanggil di `tests/` / di `scripts/`.
- `IL/SQ/SQL`: `importlib` evasion / jumlah impor `sqlalchemy` / jumlah sinyal operasi SQL/ORM.
- `BrEx/MG/D:F`: Blok `except Exception` / mutable global (di luar `__all__`) / jumlah panggilan `Decimal(...)` : `float(...)`.

### 2.1 `src/monika/domain/` Root (2 File — 108 LOC)

| # | Path File | LOC | P(D/A) | T/S | IL/SQ/SQL | BrEx/MG/D:F | Status Klasifikasi |
|---:|---|---:|---:|---:|---:|---:|---|
| 1 | [src/monika/domain/\_\_init\_\_.py](file:///D:/monika/src/monika/domain/__init__.py) | 5 | 0/0 | 0/0 | 0/0/0 | 0/0/0:0 | `HEALTHY` *(docstring mengklaim "Zero outward dependencies" — bertentangan dengan fakta)* |
| 2 | [src/monika/domain/models_resolver.py](file:///D:/monika/src/monika/domain/models_resolver.py) | 103 | 8/8 | 1/0 | 0/0/0 | 0/2/0:0 | `LAYER_VIOLATION`, `SMELL` *(injeksi ORM global via `bind_module_models`; `clear_registered_models()` tak bersihkan bound globals; tanpa lock)* |

### 2.2 `src/monika/domain/entities/` (6 File — 653 LOC)

| # | Path File | LOC | P(D/A) | T/S | IL/SQ/SQL | BrEx/MG/D:F | Status Klasifikasi |
|---:|---|---:|---:|---:|---:|---:|---|
| 3 | [src/monika/domain/entities/\_\_init\_\_.py](file:///D:/monika/src/monika/domain/entities/__init__.py) | 40 | 0/0 | 0/0 | 0/0/0 | 0/0/0:0 | `HEALTHY` *(re-export termasuk orphan `snapshots.py`)* |
| 4 | [src/monika/domain/entities/order.py](file:///D:/monika/src/monika/domain/entities/order.py) | 136 | 5/6 | 2/0 | 0/0/0 | 0/0/0:0 | `SMELL` *(harga/volume `float` tanpa guard `>0`/finite; 3x `clock.now()` di `transition_to`)* |
| 5 | [src/monika/domain/entities/order_status.py](file:///D:/monika/src/monika/domain/entities/order_status.py) | 129 | 11/12 | 4/0 | 0/0/0 | 0/0/0:0 | `SMELL` *(5 entri duplikat `OrderStatus.ABORT_REQUESTED` di `VALID_ORDER_TRANSITIONS`; CRLF)* |
| 6 | [src/monika/domain/entities/position.py](file:///D:/monika/src/monika/domain/entities/position.py) | 158 | 5/6 | 2/0 | 0/0/0 | 1/0/0:4 | `SMELL`, `TEST_POLLUTION` *(deteksi `MagicMock`/`AsyncMock` di kode produksi L80-101; default `is_paper=False`; tanpa guard `>0`/finite di model)* |
| 7 | [src/monika/domain/entities/snapshots.py](file:///D:/monika/src/monika/domain/entities/snapshots.py) | 146 | 0/1 | 0/0 | 0/0/0 | 0/0/0:0 | `UNWIRED/ORPHAN` *(0 prod caller, 0 test; `floating_pnl` fail-open `0.0` saat NaN)* |
| 8 | [src/monika/domain/entities/trade_trigger.py](file:///D:/monika/src/monika/domain/entities/trade_trigger.py) | 44 | 2/3 | 0/0 | 0/0/0 | 0/0/0:0 | `SMELL` *(0 test coverage; `trigger_type`/`status`/`condition_json` unvalidated `str`)* |

### 2.3 `src/monika/domain/ports/` (9 File — 832 LOC)

| # | Path File | LOC | P(D/A) | T/S | IL/SQ/SQL | BrEx/MG/D:F | Status Klasifikasi |
|---:|---|---:|---:|---:|---:|---:|---|
| 9 | [src/monika/domain/ports/\_\_init\_\_.py](file:///D:/monika/src/monika/domain/ports/__init__.py) | 46 | 5/5 | 4/0 | 0/0/0 | 0/0/0:0 | `SMELL` *(lupa ekspor 3 port di `repository.py`: `PaperTrade`, `MarketData`, `UserPreference`)* |
| 10 | [src/monika/domain/ports/event_publisher.py](file:///D:/monika/src/monika/domain/ports/event_publisher.py) | 32 | 0/1 | 1/0 | 0/0/0 | 0/0/0:0 | `UNWIRED/ORPHAN`, `LAYER_VIOLATION` *(0 prod caller; bocor parameter `session: Any` di port domain)* |
| 11 | [src/monika/domain/ports/execution.py](file:///D:/monika/src/monika/domain/ports/execution.py) | 59 | 1/2 | 1/0 | 0/0/0 | 0/0/0:0 | `DUPLICATE/SHIM` *(3 antarmuka broker paralel: `BrokerPort` vs `BrokerPlugin` vs `RiskPortRegistry.broker_client_factory`; return `dict[str, Any]`)* |
| 12 | [src/monika/domain/ports/harness_ports.py](file:///D:/monika/src/monika/domain/ports/harness_ports.py) | 40 | 0/1 | 1/0 | 0/0/0 | 0/0/0:0 | `UNWIRED/ORPHAN` *(0 prod caller untuk `RiskStateQueryPort`, `ApprovalHubPort`, `ToolDispatchPort`)* |
| 13 | [src/monika/domain/ports/llm.py](file:///D:/monika/src/monika/domain/ports/llm.py) | 67 | 1/2 | 1/0 | 0/0/0 | 0/0/0:0 | `SMELL` *(hanya 1 implementor `BaseLLMClient`; hampir semua caller `application/` mengimpor kelas konkret)* |
| 14 | [src/monika/domain/ports/market_data.py](file:///D:/monika/src/monika/domain/ports/market_data.py) | 36 | 1/2 | 1/0 | 0/0/0 | 0/0/0:0 | `SMELL` *(hanya 1 implementor `BrokerAdapter`; `get_bars -> Any`)* |
| 15 | [src/monika/domain/ports/notifier.py](file:///D:/monika/src/monika/domain/ports/notifier.py) | 35 | 1/2 | 1/0 | 0/0/0 | 0/0/0:0 | `SMELL` *(hanya 1 implementor `AgentNotifier`; `DiscordNotifier` tidak mewarisi `NotifierPort`)* |
| 16 | [src/monika/domain/ports/repository.py](file:///D:/monika/src/monika/domain/ports/repository.py) | 417 | 11/12 | 2/0 | 0/0/0 | 0/0/0:0 | `SMELL`, `DUPLICATE/SHIM` *(impor `RiskDataProviderProtocol` dari `domain/risk/ports.py`; `create_position` default `is_paper=False`; `create_record` hardcode `risk_pct=0.75`; CRLF)* |
| 17 | [src/monika/domain/ports/unit_of_work.py](file:///D:/monika/src/monika/domain/ports/unit_of_work.py) | 100 | 3/4 | 3/0 | 0/0/0 | 0/0/0:0 | `HEALTHY` *(kontrak UoW rapi, namun dilewati oleh mayoritas kueri langsung di `RiskGate` & `application/`)* |

### 2.4 `src/monika/domain/risk/` Root (15 File — 7.197 LOC)

| # | Path File | LOC | P(D/A) | T/S | IL/SQ/SQL | BrEx/MG/D:F | Status Klasifikasi |
|---:|---|---:|---:|---:|---:|---:|---|
| 18 | [src/monika/domain/risk/\_\_init\_\_.py](file:///D:/monika/src/monika/domain/risk/__init__.py) | 16 | 0/0 | 0/0 | 0/0/0 | 0/0/0:0 | `HEALTHY` |
| 19 | [src/monika/domain/risk/approval_hub.py](file:///D:/monika/src/monika/domain/risk/approval_hub.py) | 872 | 9/9 | 8/0 | 0/0/0 | 2/1/0:5 | `GOD_FILE`, `LAYER_VIOLATION`, `SECURITY/FINANCIAL_RISK` *(disk I/O keyfile + UI Markdown/Telegram di domain; race tanpa lock di `approve`/`reject`/`decide`; unbounded memory leak; `BoundedMandate` tak tanda tangani `status` & abaikan `max_daily_drawdown_pct`; NaN bypass; `_global_approval_hub` dead global)* |
| 20 | [src/monika/domain/risk/approval_transport.py](file:///D:/monika/src/monika/domain/risk/approval_transport.py) | 211 | 2/2 | 2/0 | 0/0/0 | 0/0/0:0 | `SECURITY/FINANCIAL_RISK`, `DUPLICATE/SHIM` *(unkeyed SHA-256 diklaim "tamper-proof anti-MITM"; `now=None` pakai `decision.decided_at`; diduplikasi shim `infrastructure/brokers/approval_transport.py`)* |
| 21 | [src/monika/domain/risk/correlation_matrix.py](file:///D:/monika/src/monika/domain/risk/correlation_matrix.py) | 137 | 3/3 | 3/0 | 0/0/0 | 0/0/0:2 | `DUPLICATE/SHIM`, `SECURITY/FINANCIAL_RISK` *(4 modul korelasi; `edge_density` hitung pasangan *hedged* sebagai kontagion -> false fuse `PROOF 15`; stateful `_is_fused`; Pearson tanpa guard NaN)* |
| 22 | [src/monika/domain/risk/crypto_audit_ledger.py](file:///D:/monika/src/monika/domain/risk/crypto_audit_ledger.py) | 249 | 0/0 | 4/0 | 0/0/0 | 2/0/0:0 | `UNWIRED/ORPHAN`, `LAYER_VIOLATION`, `SECURITY/FINANCIAL_RISK` *(0 prod caller padahal diklaim aktif di PRD FR-4.4; disk I/O + OS lock di domain; Windows `msvcrt` fail-open tanpa lock; O(N) re-hash tiap append; unkeyed SHA-256)* |
| 23 | [src/monika/domain/risk/execution_simulator.py](file:///D:/monika/src/monika/domain/risk/execution_simulator.py) | 243 | 1/1 | 3/0 | 0/0/0 | 2/0/0:12 | `SECURITY/FINANCIAL_RISK`, `LAYER_VIOLATION` *(fabricate 100 tick sintetis spread 1.5 pip saat DB+MT5 mati; NaN SL/TP lolos; `direction` invalid dianggap SELL; `volume` dead param; no `asyncio.timeout`)* |
| 24 | [src/monika/domain/risk/pending_action.py](file:///D:/monika/src/monika/domain/risk/pending_action.py) | 322 | 1/1 | 3/0 | 0/0/0 | 5/0/0:8 | `LAYER_VIOLATION`, `SECURITY/FINANCIAL_RISK` *(disk I/O relatif `.runtime/pending_orders` di domain; blocking fsync di `async def reconcile_at_boot`; broker error + >120s tandai order `FAILED` padahal mungkin filled!; `nonce=""` match sembarang posisi; `modify`/`close` dianggap `sell`)* |
| 25 | [src/monika/domain/risk/portfolio_correlation_gate.py](file:///D:/monika/src/monika/domain/risk/portfolio_correlation_gate.py) | 345 | 5/5 | 7/0 | 0/1/15 | 2/0/0:0 | `LAYER_VIOLATION`, `SECURITY/FINANCIAL_RISK` *(SQLAlchemy langsung di domain; `if not exposures:` abaikan paper `Position`; fail-open `open_positions=[]` & `corr=0.0`; `_get_usd_directional_delta` rusak pada broker suffix `EURUSDm`)* |
| 26 | [src/monika/domain/risk/portfolio_optimizer.py](file:///D:/monika/src/monika/domain/risk/portfolio_optimizer.py) | 537 | 2/2 | 7/0 | 0/0/0 | 2/0/0:37 | `UNWIRED/ORPHAN` *(kelas `PortfolioOptimizer` 0 prod caller — hanya `get_asset_group` dipakai!)*, `SECURITY/FINANCIAL_RISK` *(L405 hancurkan semua sector group caps `PROOF 4`; docstring bohong 5 solver; `converged=True` walau SLSQP gagal; `US30`/`USTEC` masuk `"OTHER"`)* |
| 27 | [src/monika/domain/risk/ports.py](file:///D:/monika/src/monika/domain/risk/ports.py) | 509 | 16/16 | 4/1 | 0/0/0 | 3/1/0:4 | `SMELL`, `DUPLICATE/SHIM` *(16 atribut global mutable `Any` di `RiskPortRegistry` bersaing dengan `ServiceContainer` & `domain/ports/`; bocor `session: Any` & `session_factory`; 2 protokol orphan; bisnis math `DefaultTimesFMAlphaCalculator` di file port)* |
| 28 | [src/monika/domain/risk/position_math.py](file:///D:/monika/src/monika/domain/risk/position_math.py) | 49 | 4/4 | 1/0 | 0/0/0 | 0/0/0:2 | `HEALTHY` *(fail-closed bersih; ironisnya diimpor di `portfolio_checks.py:26` tapi tak dipakai di `_check_total_portfolio_heat`!)* |
| 29 | [src/monika/domain/risk/position_sizing.py](file:///D:/monika/src/monika/domain/risk/position_sizing.py) | 1707 | 48/49 | 35/0 | 0/0/0 | 14/0/23:83 | `GOD_FILE`, `SECURITY/FINANCIAL_RISK`, `DUPLICATE/SHIM` *(uppercase `"BUY"` bypass SL/TP `PROOF 1`; `calculate_by_atr(NaN)` meledak 100 lot `PROOF 2`; unknown symbol jadi Forex 100k `PROOF 3`; `is_cent` ditimpa & double-divide 100x; `vol_parity` timpa `max_lot_per_symbol`; 600-LOC duplikasi `calculate` vs `calculate_with_session`; look-ahead bias EVT/pip; live fallback $10k)* |
| 30 | [src/monika/domain/risk/risk_gate.py](file:///D:/monika/src/monika/domain/risk/risk_gate.py) | 1539 | 20/21 | 42/1 | 4/8/27 | 21/0/0:28 | `GOD_FILE`, `LAYER_VIOLATION`, `SECURITY/FINANCIAL_RISK` *(4x `importlib` evasion; 8x `sqlalchemy`; 14 ORM global; `data_provider()` 0 caller; `ModularRiskRegistry()` split-brain `PROOF 13`; exit pass-through bypass BUY `PROOF 10`; `evaluate_proposal` percaya `metadata.risk_pct`; `DB_RISK_STATE_ERROR` dead code; `get_current_risk_state` kirim USD sebagai `%`; `resume_trading` lupa hapus `kill_switch.flag`; deteksi `unittest.mock` di produksi)* |
| 31 | [src/monika/domain/risk/risk_rule_plugin.py](file:///D:/monika/src/monika/domain/risk/risk_rule_plugin.py) | 209 | 2/2 | 3/0 | 0/0/0 | 2/0/0:1 | `SECURITY/FINANCIAL_RISK`, `SMELL` *(`apply_dynamic_sizing` pakai `round(lots, 2)` naik ke atas, `inf` -> `max_lot_cap`, exception -> fail-open; `IPostTradeInspectionPlugin` tak pernah dipanggil; singleton tanpa `reset_instance`)* |
| 32 | [src/monika/domain/risk/trade_proposal.py](file:///D:/monika/src/monika/domain/risk/trade_proposal.py) | 252 | 11/12 | 8/0 | 0/0/0 | 1/0/0:1 | `SECURITY/FINANCIAL_RISK`, `SMELL` *(tidak `frozen=True` padahal klaim "Immutable" `PROOF 14`; `extra="allow"`; metadata `is_backtest`/`runner` bypass staleness & R:R; skala `confluence_score` 0–100 bentrok dengan 0–20; 4 field float tak dicek NaN; `datetime.now(UTC)` langsung)* |

### 2.5 `src/monika/domain/risk/evaluators/` (6 File — 2.922 LOC)

| # | Path File | LOC | P(D/A) | T/S | IL/SQ/SQL | BrEx/MG/D:F | Status Klasifikasi |
|---:|---|---:|---:|---:|---:|---:|---|
| 33 | [src/monika/domain/risk/evaluators/\_\_init\_\_.py](file:///D:/monika/src/monika/domain/risk/evaluators/__init__.py) | 29 | 1/1 | 0/0 | 0/0/0 | 0/0/0:0 | `HEALTHY` |
| 34 | [src/monika/domain/risk/evaluators/base.py](file:///D:/monika/src/monika/domain/risk/evaluators/base.py) | 144 | 5/6 | 1/0 | 0/0/0 | 1/0/0:1 | `DUPLICATE/SHIM`, `SMELL` *(`get_trading_day_start`/`get_daily_risk_cutoff` duplikat verbatim dari `risk_gate.py:109-160`; `TYPE_CHECKING` kurang 10 atribut mixin)* |
| 35 | [src/monika/domain/risk/evaluators/execution_checks.py](file:///D:/monika/src/monika/domain/risk/evaluators/execution_checks.py) | 744 | 1/2 | 2/0 | 0/6/33 | 6/0/0:11 | `LAYER_VIOLATION`, `SECURITY/FINANCIAL_RISK` *(6x `sqlalchemy` + 6 ORM globals; `_check_consecutive_losses` hanya kueri `PaperTradeRecord` di live; `_check_max_spread` short-circuit 0.05% bypass `max_spread_points` `PROOF 11` & paper fail-open; `_check_no_duplicate` lewati `PaperTradeRecord`/`Order` pada `pair_group_id`; `_check_not_paused` commit DB di read check; `_check_sizing_valid` lolos arah invalid/NaN TP/harga negatif; 0 timeout broker)* |
| 36 | [src/monika/domain/risk/evaluators/intelligence_checks.py](file:///D:/monika/src/monika/domain/risk/evaluators/intelligence_checks.py) | 454 | 1/2 | 1/0 | 0/3/6 | 5/0/0:13 | `LAYER_VIOLATION`, `SECURITY/FINANCIAL_RISK` *(3x `sqlalchemy` + 4 ORM globals; `_check_bounded_mandate` dormant default/pasca-restart, fail-open `open_count=0` saat DB error, tak oper `leverage`; `_check_timesfm_expectancy` fail-open saat kosong/NaN TP/arah invalid & hardcode bypass strategi; `_check_analysis_quality_scores` telan error unified threshold)* |
| 37 | [src/monika/domain/risk/evaluators/market_checks.py](file:///D:/monika/src/monika/domain/risk/evaluators/market_checks.py) | 669 | 1/2 | 2/0 | 0/6/26 | 9/0/0:9 | `LAYER_VIOLATION`, `SECURITY/FINANCIAL_RISK` *(6x `sqlalchemy` + 9 ORM globals; `_check_vix_threshold` salah baca `paper_trading` & stale VIX jadi 25<30 fail-open; `_check_macro_regime` default DXY=100 fail-open & abaikan YAML `macro_gate_exempt_strategies`; `_check_adv_liquidity` fail-open `<5` bar, look-ahead bias tanpa `<= now`, tick-volume vs lot units mismatch; `_check_news_window` bug crypto weekend paper 12h vs 60h & telan error blacklist; `.rstrip("m")` dead bug pada uppercase; `trading.timeframes` path salah)* |
| 38 | [src/monika/domain/risk/evaluators/portfolio_checks.py](file:///D:/monika/src/monika/domain/risk/evaluators/portfolio_checks.py) | 882 | 1/2 | 3/0 | 0/6/30 | 6/0/5:34 | `GOD_FILE`, `LAYER_VIOLATION`, `SECURITY/FINANCIAL_RISK` *(6x `sqlalchemy` + 6 ORM globals; `check_correlation_exposure` case-sensitive `direction == pos_dir` `PROOF 12`; `_check_total_portfolio_heat` case-sensitive `pos_dir`, paper `requested_lot=None` jadi 0.01 lot undercount 20x, abaikan pending `Order`; `_check_daily_drawdown` NaN profit jadi 0% DD, case-sensitive `paper.direction`, live tanpa MT5 fail-open saat `is_paper=None`; `_check_weekly_drawdown` abaikan unrealized loss & `self.max_weekly_drawdown_pct`; `_check_copula_tail_risk` hanya cek 3 simbol, abaikan paper, tanpa zero-div guard; `_check_strategy_factor_exposure` abaikan `PaperTradeRecord` & N+1 query)* |

### 2.6 `src/monika/domain/risk/instruments/` (2 File — 278 LOC) & `invariants/` (5 File — 494 LOC)

| # | Path File | LOC | P(D/A) | T/S | IL/SQ/SQL | BrEx/MG/D:F | Status Klasifikasi |
|---:|---|---:|---:|---:|---:|---:|---|
| 39 | [src/monika/domain/risk/instruments/\_\_init\_\_.py](file:///D:/monika/src/monika/domain/risk/instruments/__init__.py) | 5 | 0/0 | 0/0 | 0/0/0 | 0/0/0:0 | `HEALTHY` |
| 40 | [src/monika/domain/risk/instruments/instruments.py](file:///D:/monika/src/monika/domain/risk/instruments/instruments.py) | 273 | 5/7 | 3/0 | 0/0/0 | 0/0/0:1 | `DUPLICATE/SHIM`, `SMELL` *(bentrok dengan `broker_plugin.InstrumentSpec` & `instrument_identity`; `G10_USD_RATES` campur direct/indirect quote; seluruh field `float`)* |
| 41 | [src/monika/domain/risk/invariants/\_\_init\_\_.py](file:///D:/monika/src/monika/domain/risk/invariants/__init__.py) | 30 | 1/1 | 1/0 | 0/0/0 | 0/0/0:0 | `HEALTHY` |
| 42 | [src/monika/domain/risk/invariants/position_count_invariant.py](file:///D:/monika/src/monika/domain/risk/invariants/position_count_invariant.py) | 78 | 1/2 | 2/0 | 0/0/0 | 0/0/0:0 | `SECURITY/FINANCIAL_RISK` *(`context.get("open_positions", [])` fail-open saat key hilang)* |
| 43 | [src/monika/domain/risk/invariants/registry.py](file:///D:/monika/src/monika/domain/risk/invariants/registry.py) | 164 | 3/4 | 3/0 | 0/0/0 | 3/0/0:0 | `SECURITY/FINANCIAL_RISK`, `SMELL` *(`register_defaults` telan `except Exception` di `logger.debug` -> registry kosong = semua lulus!; singleton tanpa lock)* |
| 44 | [src/monika/domain/risk/invariants/risk_gate_invariant.py](file:///D:/monika/src/monika/domain/risk/invariants/risk_gate_invariant.py) | 158 | 2/3 | 3/0 | 0/0/0 | 0/0/0:6 | `SECURITY/FINANCIAL_RISK` *(`stop_loss=0.0` atau `None` melompati seluruh validasi geometri `PROOF 7`; tanpa guard NaN/Inf pada entry/SL/TP; `current_drawdown_pct` default `0.0` fail-open; default limit `3.0%` drift dari `4.0%`)* |
| 45 | [src/monika/domain/risk/invariants/state_immutability_invariant.py](file:///D:/monika/src/monika/domain/risk/invariants/state_immutability_invariant.py) | 64 | 0/1 | 2/0 | 0/0/0 | 1/0/0:0 | `UNWIRED/ORPHAN` *(0 prod caller — tak pernah dipasang di node LangGraph mana pun!)* |

### 2.7 `src/monika/domain/execution/` (9 File — 1.976 LOC)

| # | Path File | LOC | P(D/A) | T/S | IL/SQ/SQL | BrEx/MG/D:F | Status Klasifikasi |
|---:|---|---:|---:|---:|---:|---:|---|
| 46 | [src/monika/domain/execution/\_\_init\_\_.py](file:///D:/monika/src/monika/domain/execution/__init__.py) | 31 | 0/0 | 0/0 | 0/0/0 | 0/0/0:0 | `HEALTHY` |
| 47 | [src/monika/domain/execution/base.py](file:///D:/monika/src/monika/domain/execution/base.py) | 25 | 0/0 | 1/0 | 0/0/0 | 0/0/0:0 | `UNWIRED/ORPHAN`, `DUPLICATE/SHIM` *(kelas kosong deprecated `_ExecutionServiceMixinBase: pass`, 0 prod caller)* |
| 48 | [src/monika/domain/execution/bracket_optimizer.py](file:///D:/monika/src/monika/domain/execution/bracket_optimizer.py) | 302 | 2/2 | 3/0 | 0/0/0 | 1/0/0:14 | `SECURITY/FINANCIAL_RISK` *(diam-diam membalik SL/TP terbalik & mensintesis SL saat `SL=0`, melanggar PRD FR-3.4 & ADR-002 fail-closed; hardcode komoditas; `round()` float)* |
| 49 | [src/monika/domain/execution/broker_plugin.py](file:///D:/monika/src/monika/domain/execution/broker_plugin.py) | 282 | 5/6 | 5/0 | 0/0/0 | 1/0/0:9 | `DUPLICATE/SHIM`, `SECURITY/FINANCIAL_RISK` *(`InstrumentSpec` bentrok 10x–1000x dengan `risk/instruments.py` untuk ETH/US500/Equity CFD; `except Exception: pass` L71; `datetime.now` langsung; default `is_paper=False`; CRLF)* |
| 50 | [src/monika/domain/execution/order_creator.py](file:///D:/monika/src/monika/domain/execution/order_creator.py) | 141 | 4/6 | 4/0 | 0/0/0 | 0/0/0:2 | `LAYER_VIOLATION`, `SMELL` *(injeksi ORM `Order` via global `_order_class`; `order_type` unvalidated; `validate_order_parameters` meloloskan `sl=None`)* |
| 51 | [src/monika/domain/execution/order_emulator.py](file:///D:/monika/src/monika/domain/execution/order_emulator.py) | 620 | 1/2 | 7/0 | 0/0/0 | 2/0/0:18 | `SECURITY/FINANCIAL_RISK`, `SMELL` *(race condition `is_modifying` di luar `self._lock` -> double SL modify; no timeout; standalone mode fail-open `return True`; NaN bid/ask; JPY digits `2` vs `3`; tumpang tindih dengan `TrailingStopManager`)* |
| 52 | [src/monika/domain/execution/sizing_calculator.py](file:///D:/monika/src/monika/domain/execution/sizing_calculator.py) | 69 | 3/5 | 2/0 | 0/0/0 | 1/0/0:1 | `SMELL` *(salah nama: 0 fungsi sizing, hanya drift & slippage; `compute_slippage_pips` tak cek `NaN`/`Inf`)* |
| 53 | [src/monika/domain/execution/state_machine.py](file:///D:/monika/src/monika/domain/execution/state_machine.py) | 145 | 0/2 | 3/0 | 0/0/0 | 0/0/0:0 | `UNWIRED/ORPHAN`, `DUPLICATE/SHIM` *(0 direct prod caller; duplikat `OrderEntity.transition_to` tapi menjatuhkan `executed_price`/`ticket`/`filled_volume` pada fallback L80-90; global `_lifecycle_handler` + `session: Any`)* |
| 54 | [src/monika/domain/execution/verification_engine.py](file:///D:/monika/src/monika/domain/execution/verification_engine.py) | 361 | 2/3 | 5/0 | 0/0/0 | 4/0/0:23 | `SECURITY/FINANCIAL_RISK` *(TP terbalik lulus `PROOF 5`; tiket hilang di broker `verified=True` `PROOF 6`; `BrokerPlugin` return `PositionData` bukan `dict` sehingga `matched` selalu `None`; NaN confidence/quote_age lolos; paper tanpa key `sl` lolos; no timeout; dead `max_risk_per_trade_pct`)* |

### 2.8 `src/monika/domain/market/` (13 File — 3.333 LOC)

| # | Path File | LOC | P(D/A) | T/S | IL/SQ/SQL | BrEx/MG/D:F | Status Klasifikasi |
|---:|---|---:|---:|---:|---:|---:|---|
| 55 | [src/monika/domain/market/\_\_init\_\_.py](file:///D:/monika/src/monika/domain/market/__init__.py) | 19 | 0/0 | 0/0 | 0/0/0 | 0/0/0:0 | `HEALTHY` |
| 56 | [src/monika/domain/market/bias_utils.py](file:///D:/monika/src/monika/domain/market/bias_utils.py) | 57 | 8/8 | 1/0 | 0/0/0 | 0/1/0:0 | `HEALTHY` *(kecil & jelas; `_STRONG_MAP` sebaiknya `MappingProxyType`)* |
| 57 | [src/monika/domain/market/candle_ring_buffer.py](file:///D:/monika/src/monika/domain/market/candle_ring_buffer.py) | 410 | 5/5 | 7/0 | 0/0/0 | 2/0/0:10 | `SMELL`, `SECURITY/FINANCIAL_RISK` *(`on_tick` menimpa volume bar menjadi `0.0` dan tak cek NaN; timestamp rusak jadi epoch `0`; out-of-order bar merusak urutan; alokasi buffer NumPy sia-sia saat Rust aktif; singleton unbounded `_buffers`)* |
| 58 | [src/monika/domain/market/currency_utils.py](file:///D:/monika/src/monika/domain/market/currency_utils.py) | 73 | 11/11 | 3/0 | 0/0/0 | 0/0/0:0 | `SMELL` *(`US30`/`USTEC`/`US500` return `("USD", "USD")` duplikat; unknown symbol diam-diam jadi `("USD",)`)* |
| 59 | [src/monika/domain/market/direction.py](file:///D:/monika/src/monika/domain/market/direction.py) | 34 | 0/0 | 1/0 | 0/0/0 | 0/0/0:0 | `UNWIRED/ORPHAN` *(0 prod caller — seluruh modul lain menulis `.strip().lower()` sendiri dan memicu bug `PROOF 1`/`PROOF 8b`/`PROOF 12`; CRLF)* |
| 60 | [src/monika/domain/market/dynamic_correlation.py](file:///D:/monika/src/monika/domain/market/dynamic_correlation.py) | 324 | 4/4 | 4/0 | 0/2/13 | 2/0/0:12 | `LAYER_VIOLATION`, `SECURITY/FINANCIAL_RISK`, `DUPLICATE/SHIM` *(2x `sqlalchemy` + 5x `resolve_model`; model tidak tersedia -> `0.0` fail-open; duplikat tanggal -> Cartesian join; fabrikasi yield 4.25%/4.10%; suffix broker tak di-strip)* |
| 61 | [src/monika/domain/market/instrument_identity.py](file:///D:/monika/src/monika/domain/market/instrument_identity.py) | 503 | 47/47 | 3/0 | 0/0/0 | 1/0/0:0 | `LAYER_VIOLATION`, `SMELL` *(disk I/O sinkron di domain L43-45; `SOLUSD`/`XRPUSD`/`ADAUSD` salah klasifikasi jadi `FOREX` pip `0.0001`; `"CENT"` tanpa titik di suffix list berisiko potong ticker; bentrok `point_size` dengan `instruments.py`)* |
| 62 | [src/monika/domain/market/market_data_bus.py](file:///D:/monika/src/monika/domain/market/market_data_bus.py) | 111 | 3/4 | 3/0 | 0/0/0 | 0/0/0:0 | `SMELL` *(`has_sufficient_bars` memanggil `get_buffer` yang mengalokasikan buffer baru 48KB+Rust hanya untuk pengecekan baca -> OOM leak 24/7; singleton lapis ganda)* |
| 63 | [src/monika/domain/market/news_impact_keywords.py](file:///D:/monika/src/monika/domain/market/news_impact_keywords.py) | 203 | 4/4 | 2/0 | 0/0/0 | 0/0/0:0 | `SMELL` *(`"naval blockade"` masuk `DEESCALATION_KEYWORDS` L151!; `"qt"` 2-huruf di `HIGH_IMPACT_KEYWORDS` L168 rawan false positive substring)* |
| 64 | [src/monika/domain/market/playbook_screener.py](file:///D:/monika/src/monika/domain/market/playbook_screener.py) | 1252 | 4/5 | 3/0 | 1/0/0 | 1/1/0:40 | `GOD_FILE`, `LAYER_VIOLATION`, `SECURITY/FINANCIAL_RISK`, `DUPLICATE/SHIM` *(`importlib` evasion L212; `STRONG_DOLLAR_EXPANSION` diklasifikasi `ALIGNED` untuk BUY `PROOF 9`; fallback `ATR=1.0` buat SL negatif pada EURUSD; re-implementasi EMA/RSI/ATR/Stoch/BB/fake-Supertrend; `"dev"` match sembarang nama; `_PRICE_PRECISION` bentrok; `datetime.now` langsung; CRLF)* |
| 65 | [src/monika/domain/market/session_info.py](file:///D:/monika/src/monika/domain/market/session_info.py) | 88 | 3/3 | 2/0 | 0/0/0 | 0/0/0:0 | `SMELL` *(skema dict return berbeda weekend vs weekday; `current_time_utc` tak konversi `dt` ke UTC dulu; celah 17:00:01–17:00:59 NY; tak sadar aset 24/7)* |
| 66 | [src/monika/domain/market/swap_estimator.py](file:///D:/monika/src/monika/domain/market/swap_estimator.py) | 108 | 3/3 | 3/0 | 0/0/0 | 1/0/0:13 | `LAYER_VIOLATION`, `SECURITY/FINANCIAL_RISK` *(`mt5_client` langsung di domain tanpa timeout; `swap_mode=0` DISABLED dipaksa jadi mode `1` `PROOF 16`; `holding_hours < 24` return `0.0` walau lewati rollover; `start_time` tak dinormalisasi UTC; hardcode rate FBS)* |
| 67 | [src/monika/domain/market/usd_strength_proxy.py](file:///D:/monika/src/monika/domain/market/usd_strength_proxy.py) | 151 | 4/4 | 0/0 | 0/2/4 | 4/2/0:3 | `LAYER_VIOLATION`, `SECURITY/FINANCIAL_RISK` *(0 test coverage; 2x `sqlalchemy` + `resolve_model`; lupa oper `as_of` ke `provider.get_recent_price_bars` -> look-ahead bias; pembagian nol L143; `except Exception: pass`)* |

### 2.9 `src/monika/domain/macro/` (2 File — 219 LOC) & `domain/harness/` (2 File — 115 LOC)

| # | Path File | LOC | P(D/A) | T/S | IL/SQ/SQL | BrEx/MG/D:F | Status Klasifikasi |
|---:|---|---:|---:|---:|---:|---:|---|
| 68 | [src/monika/domain/macro/\_\_init\_\_.py](file:///D:/monika/src/monika/domain/macro/__init__.py) | 13 | 0/0 | 0/0 | 0/0/0 | 0/0/0:0 | `HEALTHY` |
| 69 | [src/monika/domain/macro/regime_classifier.py](file:///D:/monika/src/monika/domain/macro/regime_classifier.py) | 206 | 2/3 | 3/0 | 0/0/0 | 0/0/0:9 | `SECURITY/FINANCIAL_RISK`, `DUPLICATE/SHIM` *(`dxy=NaN`/`0`/`<=0` diam-diam jadi `100.0` `NEUTRAL` fail-open `PROOF 8a`; `direction="LONG"`/invalid selalu lolos `PROOF 8b`; hardcode substring komoditas/crypto; 4+ regime classifier di codebase)* |
| 70 | [src/monika/domain/harness/\_\_init\_\_.py](file:///D:/monika/src/monika/domain/harness/__init__.py) | 20 | 0/0 | 0/0 | 0/0/0 | 0/0/0:0 | `HEALTHY` |
| 71 | [src/monika/domain/harness/models.py](file:///D:/monika/src/monika/domain/harness/models.py) | 95 | 6/8 | 4/0 | 0/0/0 | 0/0/0:0 | `HEALTHY` *(dataclass frozen murni & bersih; satu catatan kecil: `HarnessDiff.added`/`modified` default `dict` bisa dimutasi meski frozen)* |

**Rekap Sensus 100% Fase 2**: `2 + 6 + 9 + 15 + 6 + 2 + 5 + 9 + 13 + 2 + 2` = **71 file Python**, total **18.127 LOC**.

---

## 3. Evaluasi 12 Dimensi Audit (A1 s/d A12) & Matriks 35+ Aturan `RiskGate`

### 3.1 Dimensi A1 — Kemurnian Layer & Kepatuhan Clean Architecture (*Layer Boundary Integrity*)

**Status: CRITICAL FAILURE (18 / 100)**

`OVERVIEW.md` §1.3 menyatakan: *"Domain Layer (`src/monika/domain`): Pure Python / NumPy: zero network, zero database, zero framework imports."* Kontrak `.importlinter` #2 melarang `monika.domain` mengimpor `monika.{interfaces,application,infrastructure}`. Secara permukaan `lint-imports.exe` hijau, namun forensik AST membongkar **4 mekanisme penyelundupan infrastruktur masif**:

1. **Penyelundupan Dinamis `importlib.import_module()` (5 titik)**:
   - [risk_gate.py](file:///D:/monika/src/monika/domain/risk/risk_gate.py#L397), `#L424`, `#L868`, `#L889`: `importlib.import_module("monika.infrastructure.database.db")` -> membuka `db_mod.get_read_session()` langsung dari dalam `RiskGate.evaluate()` dan `evaluate_proposal()`. Ironisnya, baris `#L1466` di file yang sama sudah menggunakan `get_default_session_factory()` dari port!
   - [playbook_screener.py](file:///D:/monika/src/monika/domain/market/playbook_screener.py#L212): `importlib.import_module("monika.infrastructure.storage.playbook_catalog_repository")` untuk menginstansiasi `PlaybookCatalogRepository()` secara langsung.
2. **Injeksi Kelas SQLAlchemy ORM ke `globals()` Domain via `models_resolver.py` & `OrderCreator` (75 pemanggilan)**:
   - [models_resolver.py](file:///D:/monika/src/monika/domain/models_resolver.py#L36-L52) memutasi kamus `globals()` milik `risk_gate.py` (14 model), `execution_checks.py` (6 model), `portfolio_checks.py` (6 model), `market_checks.py` (9 model), `intelligence_checks.py` (4 model), serta dipanggil secara dinamis oleh `portfolio_correlation_gate.py`, `dynamic_correlation.py`, dan `usd_strength_proxy.py`.
   - Produsen pendaftarannya **hanya berjalan sebagai efek samping impor** di [infrastructure/database/models.py](file:///D:/monika/src/monika/infrastructure/database/models.py#L235-L240), bukan di `bootstrap.py`. Jika modul domain diimpor sebelum `models.py`, seluruh variabel ORM bernilai `None`.
   - Pola serupa diulangi di [order_creator.py](file:///D:/monika/src/monika/domain/execution/order_creator.py#L29-L43) (`OrderCreator.set_order_class(Order)` disuntik via efek samping impor di `application/execution/service/__init__.py:23`).
3. **34 Impor Langsung `sqlalchemy` & 154 Operasi SQL/ORM di 8 Modul Domain**:
   - `risk_gate.py` (8 impor, 27 sinyal SQL — termasuk `session.add`, `session.flush`, `session.commit`!), `execution_checks.py` (6/33 — termasuk `session.commit()` di `_check_not_paused`!), `portfolio_checks.py` (6/30), `market_checks.py` (6/26), `intelligence_checks.py` (3/6), `dynamic_correlation.py` (2/13), `usd_strength_proxy.py` (2/4), `portfolio_correlation_gate.py` (1/15).
4. **Akses Filesystem, OS-Lock, Broker Socket & UI Rendering di dalam Domain**:
   - Filesystem langsung: `risk_gate.py:521` (`kill_switch.flag`), `approval_hub.py:51-64` (`os.open`/`mandate_secret.key` + `os.getenv`), `pending_action.py:98-244` (`os.fsync`/`os.replace`/`.runtime/pending_orders`), `crypto_audit_ledger.py:66-218` (`msvcrt.locking`/`fcntl.flock`/`os.fsync`), `instrument_identity.py:43-45` (`cfg_path.read_text()`), `playbook_screener.py:236` (`Path("skills/trading/playbooks").resolve()`).
   - Broker I/O langsung (`mt5_client`): `risk_gate.py`, `position_sizing.py`, `execution_checks.py`, `market_checks.py`, `portfolio_checks.py`, `execution_simulator.py`, `pending_action.py`, `verification_engine.py`, `swap_estimator.py`.
   - UI Presentation di Domain: `approval_hub.py:679-714` merender Markdown GitHub dan tombol inline keyboard Telegram; `playbook_screener.py:102-167` merender kartu prompt LLM.

### 3.2 Dimensi A2 — Deteksi Arsitektur Tambal Sulam (*Patchwork*), Duplikasi & Subsistem Paralel

**Status: HIGH SMELL (36 / 100)**

Audit menemukan **8 klaster duplikasi parah** di dalam dan lintas layer Fase 2:
1. **Refactoring Setengah Jalan `RiskDataProviderProtocol` vs SQLAlchemy Langsung**: `SqlAlchemyRiskRepository` ([risk_repository.py](file:///D:/monika/src/monika/infrastructure/database/repositories/risk_repository.py#L43-L613)) sudah lengkap dan diregistrasi di `bootstrap.py:405`, namun `RiskGate.data_provider()` (`risk_gate.py:232`) tidak pernah dipanggil sekalipun. Hanya `position_sizing.py`, `execution_simulator.py`, `usd_strength_proxy.py` (fallback ke SQL), dan `portfolio_correlation_gate.py` (fallback dari SQL!) yang memakainya sebagian.
2. **Enam Definisi Spesifikasi Instrumen (`pip_size`/`contract_size`/`digits`) yang Saling Bertolak Belakang**:
   - `domain/risk/instruments/instruments.py` (`ETHUSD cs=10`, `US500 cs=10`, `Equity cs=100`, `USDJPY digits=3`)
   - `domain/execution/broker_plugin.py:40-72` (`ETHUSD cs=1.0` **10x beda!**, `US500 cs=1.0` **10x beda!**, `Equity cs=100_000.0` **1000x beda!**)
   - `domain/market/instrument_identity.py:128-350` (`US30 point=1.0`, `USTEC point=0.1`, `SOLUSD` jadi `FOREX`)
   - `domain/market/playbook_screener.py:23-40` (`_PRICE_PRECISION`: `XTIUSD=3`, `BTCUSD=1`)
   - `domain/execution/order_emulator.py:166-199` (`JPY digits=2` bukan `3`!)
   - `domain/risk/evaluators/execution_checks.py:425-434` (`XAG pip=0.001`, `ETH pip=1.0`, `US500 pip=1.0`!)
   - Plus `domain/execution/bracket_optimizer.py:21-35` (fallback ke-7).
3. **Tiga Modul "Sizing / Math" + Duplikasi 600 LOC di `PositionSizer`**:
   - `domain/risk/position_sizing.py` (1.707 LOC): `calculate_with_session()` (600 LOC) dan `calculate()` (362 LOC) adalah hasil copy-paste yang kini divergen pada 7 perilaku kritis (margin buffer, VIX `None`, quantize pips, broker affix strip, urutan `vol_parity` vs `max_lot_cfg`, `_risk_cfg()`).
   - `domain/execution/sizing_calculator.py` (69 LOC): salah nama — hanya berisi `validate_price_drift` dan `compute_slippage_pips`, bukan kalkulasi lot.
   - `domain/risk/position_math.py` (49 LOC): berisi `validated_stop_distance()`, dipakai di `_check_daily_drawdown` tetapi **diabaikan** di `_check_total_portfolio_heat` (padahal diimpor di file yang sama!).
4. **Dua Lokasi Port (`domain/ports/*` vs `domain/risk/ports.py`) & Tiga Antarmuka Broker**:
   - `domain/ports/repository.py:21` mengimpor `RiskDataProviderProtocol` dari `domain/risk/ports.py` untuk membuat subclass kosong `RiskRepositoryPort`.
   - Tiga definisi broker terpisah: `BrokerPort` (`domain/ports/execution.py`), `BrokerPlugin` (`domain/execution/broker_plugin.py`), dan `RiskPortRegistry.broker_client_factory` (`domain/risk/ports.py`).
5. **Empat Modul Korelasi Tumpang Tindih**:
   - `domain/market/dynamic_correlation.py` (EWMA/rolling + SQL langsung + static fallback)
   - `domain/risk/portfolio_correlation_gate.py` (matrix + USD delta + sector cap + SQL langsung)
   - `domain/risk/correlation_matrix.py` (wrapper + Pearson manual + Schmitt fuse bug)
   - `application/analysis/calculators/rolling_correlation_calculator.py` (rolling Pearson + z-score + SQL langsung terpisah!).
6. **Empat+ Modul Regime Classifier**:
   - `domain/macro/regime_classifier.py` (DXY + US10Y macro admissibility)
   - `application/analysis/calculators/regime_classifier.py` (shim ke `technical_regime_calculator.py`, ADX/BB/Donchian)
   - `application/analysis/calculators/hmm_regime.py` (`HMMRegimeClassifier`)
   - `domain/indicators/regime_detector.py` (Schmitt trigger contagion).
7. **Duplikasi `ApprovalTransport` & Protokol Yatim**:
   - `domain/risk/approval_transport.py` (211 LOC) diduplikasi oleh shim `infrastructure/brokers/approval_transport.py` (29 LOC). Sementara `ApprovalTransportProtocol` di `domain/risk/ports.py:191-202` mendefinisikan method `seal_request`/`verify_decision` yang **tidak cocok** dengan API `ApprovalTransport` (`create_request`/`create_decision`/`verify_binding`)!
8. **Duplikasi Internal Domain**:
   - `get_trading_day_start()` & `get_daily_risk_cutoff()` disalin verbatim di `risk_gate.py:109-160` DAN `evaluators/base.py:21-68`.
   - `OrderEntity.transition_to()` (`entities/order.py:62-125`) diduplikasi di `OrderStateMachine.transition()` (`execution/state_machine.py:66-90`) DAN di `infrastructure/database/domain_models/trading.py:189-244` (`Order.transition_to`)!
   - `playbook_screener.py:287-379` menduplikasi EMA, RSI, ATR, Stochastic, Bollinger, dan Supertrend yang sudah ada di `domain/indicators/` & Rust!

### 3.3 Dimensi A3 — Kebenaran *Wiring*, Dependency Injection & Integrasi *End-to-End*

**Status: CRITICAL FAILURE (20 / 100)**

- **Split-Brain `RiskGate` di 19 Titik Instansiasi**: Alih-alih memakai satu *instance* dari `ServiceContainer`, 19 lokasi di `application/` dan `interfaces/` memanggil `RiskGate(settings)` langsung. Bahkan `bootstrap.py:325` mendaftarkan `RiskGate(settings=c.get("settings", {}))` **tanpa `mt5_client` dan tanpa `flash_crash_detector`**. Akibatnya: (a) hot-reload/TTL override pada satu instance tidak terlihat oleh instance lain, (b) `_check_flash_crash_cooldown` mati (*fail-open*) pada hampir semua jalur, (c) `_check_daily_drawdown` live tidak punya `self._mt5` di dashboard/telegram/chat!
- **Split-Brain `ModularRiskRegistry` (`PROOF 13`)**: `PluginEngine` mendaftarkan aturan risiko ke `ModularRiskRegistry.get_instance()`, sedangkan `RiskGate.__init__:230` membuat `ModularRiskRegistry()` kosong lokal.
- **4 Sistem Service Locator Bertabrakan**: `ServiceContainer` (`core/container.py`), `RiskPortRegistry` (16 global di `domain/risk/ports.py`), `models_resolver` (`_REGISTERED_MODELS`), plus 6 singleton mandiri (`ApprovalHub`, `RingBufferHub`, `MarketDataBus`, `InvariantRegistry`, `ModularRiskRegistry`, `PlaybookRegistry`) dan 2 class-level injector (`OrderCreator._order_class`, `OrderStateMachine._lifecycle_handler`).
- **Silent Failure di `ensure_risk_ports_registered()` ([bootstrap.py](file:///D:/monika/src/monika/application/bootstrap.py#L495-L496))**: Seluruh 16 registrasi port dibungkus satu `try ... except Exception: logger.warning(...)`. Jika satu import di tengah gagal (misal `PaperTracker`), seluruh port setelahnya (termasuk `data_freshness_validator` dan `session_factory`) tidak pernah teregistrasi, dan aplikasi tetap boot!
- **Mismatch Signature / Kontrak Antar-Layer**:
  - `EvidenceFirstVerifier.post_execution_reconciliation` (`verification_engine.py:308`) mengharapkan `list[dict]`, sedangkan `BrokerPlugin.get_open_positions()` (`broker_plugin.py:250`) mengembalikan `List[PositionData]` (dataclass) -> `isinstance(p, dict)` selalu `False` -> `matched` selalu `None` -> `verified=True` palsu!
  - `macro_bias_filter.py:133` masih mengecek `hasattr(RegimeClassifier, "check_trade_alignment")` (nama method usang yang tidak ada di `RegimeClassifier`).

### 3.4 Dimensi A4 — Deteksi *Orphan Modules*, *Dead Code* & Artefak Nyasar

**Status: HIGH SMELL (38 / 100)**

- **8 Modul Non-`__init__` dengan 0 Direct Prod Callers** (rincian lengkap di Bagian 5.1): `entities/snapshots.py`, `execution/base.py`, `execution/state_machine.py`, `market/direction.py`, `ports/event_publisher.py`, `ports/harness_ports.py`, `risk/crypto_audit_ledger.py`, `risk/invariants/state_immutability_invariant.py`.
- **Kelas & Cabang Mati (*Dead Code*) di Dalam Modul Aktif**:
  - Seluruh kelas `PortfolioOptimizer` (`portfolio_optimizer.py:90-537`, 447 LOC) memiliki **0 production callers**.
  - `RiskGate.data_provider()` (`risk_gate.py:232-238`) memiliki **0 callers**.
  - `DB_RISK_STATE_ERROR` fail-closed handler (`risk_gate.py:999-1009`) **100% unreachable** karena `_get_risk_state()` (`L1186`) menelan semua exception dan mengembalikan `None`.
  - `_get_instrument_spec_dynamic` unknown-symbol return `None` (`position_sizing.py:1337-1338`) **100% unreachable** karena `get_instrument_spec()` (`L1707`) selalu mengembalikan fallback Forex.
  - `EvidenceFirstVerifier.max_risk_per_trade_pct` (`verification_engine.py:35`) dihitung tetapi tidak pernah dibaca.
  - `_global_approval_hub` (`approval_hub.py:868`) tidak pernah dipakai.
  - `BoundedMandate.max_daily_drawdown_pct` (`approval_hub.py:160`) tidak pernah divalidasi di `validate_mandate()`.
  - `IPostTradeInspectionPlugin` (`risk_rule_plugin.py:75-89`) bisa didaftarkan tapi tidak punya runner method.
  - `ExecutionSimulator.simulate_execution(..., volume=0.1)` (`execution_simulator.py:131`): parameter `volume` tidak pernah dipakai.
  - `InstrumentRegistryProtocol` & `ApprovalTransportProtocol` (`risk/ports.py:180-202`): 0 implementor, 0 caller.
  - Artefak runtime nyasar di `src/monika/domain/`: **0 file** (bersih).

### 3.5 Dimensi A5 — *Anti-Patterns*, *God Objects*, *Mixin Soup* & *Code Smells*

**Status: HIGH SMELL (38 / 100)**

- **5 God Files (`> 800 LOC`)**: `position_sizing.py` (`1.707 LOC`), `risk_gate.py` (`1.539 LOC`), `playbook_screener.py` (`1.252 LOC`, 1 method `screen()` = 804 baris!), `portfolio_checks.py` (`882 LOC`), `approval_hub.py` (`872 LOC`).
- **Mixin Soup pada `RiskGate`**: `RiskGate` mewarisi 4 mixin (`RiskExecutionChecksMixin`, `RiskPortfolioChecksMixin`, `RiskMarketChecksMixin`, `RiskIntelligenceChecksMixin`) yang mengakses atribut `self.*` secara implisit; `_RiskGateMixinBase` di `evaluators/base.py:75-85` hanya mendeklarasikan 9 dari 19+ atribut `RiskGate`.
- **108 Blok `except Exception`**: Banyak yang melakukan `pass` atau `logger.debug(...)` di jalur keamanan finansial (misal `position_sizing.py:498,527,554,570`, `intelligence_checks.py:287,438`, `market_checks.py:374`, `portfolio_checks.py:544`, `risk_gate.py:1029,1186`).
- **10+ State Global Mutable / Singleton**: `_REGISTERED_MODELS`, `_BOUND_MODULE_GLOBALS`, `RiskPortRegistry` (16 atribut), `ApprovalHub._instance`, `RingBufferHub._instance`, `MarketDataBus._instance`, `InvariantRegistry._instance`, `ModularRiskRegistry._instance`, `PlaybookRegistry._cached_specs`/`_repository`, `OrderCreator._order_class`, `OrderStateMachine._lifecycle_handler`, `PositionSizer._usdjpy_rate_cache`.
- **Standar Logger Non-Kanonik**: Mayoritas modul menggunakan nama hardcoded `"TradingAgent.*"` bukan `logging.getLogger(__name__)` (`AGENTS.md §5.3`). Line endings campuran CRLF/LF pada `order_status.py`, `repository.py`, `broker_plugin.py`, `direction.py`, `playbook_screener.py`.

### 3.6 Dimensi A6 — Inkonsistensi, Kontradiksi & *Drift* (Kode vs `PRD.md` vs `settings.example.yaml` vs `ADR`)

**Status: HIGH DRIFT (35 / 100)**

| Item / Kontrak | Klaim Dokumen / `settings.example.yaml` | Fakta Eksak di Kode Fase 2 |
|---|---|---|
| **ADR-002 Fail-Closed & PRD FR-3.4** | Tolak proposal dengan geometri SL terbalik/hilang; fail-closed pada NaN/error | `BracketOptimizer` membalik & mensintesis SL; `PositionSizer` loloskan `"BUY"` terbalik; `EvidenceFirstVerifier` loloskan TP terbalik & tiket hilang; `assert_risk_gate_invariants` loloskan `SL=0.0` |
| **PRD FR-4.1 #34 Modular Risk Plugins** | `RiskGate` mengeksekusi plugin aturan risiko eksternal | `RiskGate.__init__:230` buat `ModularRiskRegistry()` kosong; plugin dari `PluginEngine` tidak pernah dijalankan (`PROOF 13`) |
| **PRD FR-4.2 Portfolio Optimizer** | Alokasi risk parity & turnover-aware aktif | Kelas `PortfolioOptimizer` 0 prod caller; `solve_turnover_aware` L405 menghancurkan seluruh sector caps (`PROOF 4`); docstring klaim 5 solver padahal hanya 4 |
| **PRD FR-4.4 Crypto Audit Ledger** | Ledger audit kriptografis aktif | `crypto_audit_ledger.py` memiliki **0 prod callers** |
| **PRD FR-4.1 #15 Weekend Exemption** | `settings.example.yaml:59` hanya `exempted_symbols: [BTCUSD]` | `market_checks.py:152,181` hardcode `("BTC", "ETH")` sehingga `ETHUSD` tak bisa dinonaktifkan lewat config |
| **YAML `trading.mt5.timeframes`** | `settings.example.yaml:297` menempatkan `timeframes` di bawah `trading.mt5` | `market_checks.py:69` membaca `trading.timeframes` (tidak ada di YAML -> selalu fallback hardcoded) |
| **YAML `macro_gate_exempt_strategies`** | `settings.example.yaml:171`: `[gap_fade]` | `market_checks.py:523-529` mengabaikan YAML & hardcode 4 strategi lain (tidak termasuk `gap_fade`) |
| **YAML vs Default Risiko** | `vix_thresholds: {20,25,30,40}`, `max_daily_trades: 8`, `post_sl_cooldown_hours: 1` | Kode default: `vix={15,20,25,30}`, `max_daily_trades=3`, `post_sl_cooldown_hours=6`, `risk_gate_invariant` `max_drawdown=3.0%` |
| **YAML `timesfm.min_probabilistic_expectancy`** | `settings.example.yaml:287`: `1.05` | Tidak pernah dibaca di `intelligence_checks.py` |
| **Kunci Konfigurasi Tanpa Schema/YAML** | Tidak ada di `settings.example.yaml` | `max_risk_per_trade`, `minimum_sl_pips`, `max_slippage_pips` (`verification_engine.py`); `volatility_parity`, `is_cent_account`, `min_margin_level_pct`, `max_lot_size` (`position_sizing.py`); `slippage_sandbox_enabled` (`execution_simulator.py`) |
| **Skala `confluence_score`** | `risk_defaults.py` & `RiskGate`: skala `0–20` | `TradeProposal.confluence_score` (`trade_proposal.py:37`): skala `0.0–100.0`, default `50.0` |
| **Fallback Spaghetti Konfigurasi** | 1 kunci kanonik | `trading.risk` vs `risk`; `trading.paper_trading` vs `paper_trading`; `max_weekly_drawdown_percent` vs `_pct`; `risk_percent_per_trade` vs `max_risk_per_trade_percent` vs `risk_per_trade_pct` |
| **AST Docs Sync (`INDEX.md`/`STRUCTURE.md`)** | Harus 100% sinkron | `generate_ast_docs.py --check` gagal langsung pada HEAD `af9193e8` |

### 3.7 Dimensi A7 — Integritas *Mechanical Fortress*, Presisi Finansial & Matriks Audit 35+ Aturan `RiskGate`

**Status: CRITICAL FAILURE (24 / 100)**

#### A. Matriks Audit Forensik Seluruh 35+ Aturan `RiskGate` (`risk_gate.py` & `evaluators/*`)

| # | Nama Check / Aturan | File & Baris | Mode Default / Kosong / Error | Klasifikasi | Celah *Fail-Open* / Bug Eksak yang Ditemukan |
|---:|---|---|---|---|---|
| 0 | Asymmetric Exit Pass-Through | [risk_gate.py](file:///D:/monika/src/monika/domain/risk/risk_gate.py#L492-L505) | Cek sebelum kill-switch | `CRITICAL FAIL-OPEN` | `analysis.action == "close"` meloloskan **opening `direction="BUY"`** dengan bypass 100% seluruh 35 cek termasuk kill-switch & ekuitas $0 (`PROOF 10`). |
| 1 | Emergency Disk Kill Switch | [risk_gate.py](file:///D:/monika/src/monika/domain/risk/risk_gate.py#L518-L532) | Fail-closed jika file ada | `PARTIAL` | `resume_trading()` (`L1334-1371`) tidak menghapus `data/kill_switch.flag`; di-skip saat `is_backtest=True`. |
| 2 | Live Capital Availability | [risk_gate.py](file:///D:/monika/src/monika/domain/risk/risk_gate.py#L533-L552) | Cek `<= 0` | `CRITICAL FAIL-OPEN` | Tidak ada cek `math.isfinite(account_equity)` -> `account_equity=float("nan")` lolos (`nan <= 0` = `False`). |
| 3 | `daily_trade_count` | [execution_checks.py](file:///D:/monika/src/monika/domain/risk/evaluators/execution_checks.py#L251-L305) | Baca `trading.risk` | `PARTIAL` | Mengabaikan `self.max_daily_trades` (hot-reload/root config); tidak menghitung `Order` in-flight (race burst bisa tembus limit); paper hanya hitung `PaperTradeRecord`. |
| 4 | `trading_not_paused` | [execution_checks.py](file:///D:/monika/src/monika/domain/risk/evaluators/execution_checks.py#L183-L249) | DB read + write! | `SMELL / LAYER` | Memutasi & `session.commit()` di dalam evaluasi read-only; naive vs aware `exp_dt` telan `TypeError` di `except Exception: pass` (`L218`). |
| 5 | `edge_status_not_paused` | [intelligence_checks.py](file:///D:/monika/src/monika/domain/risk/evaluators/intelligence_checks.py#L330-L346) | Query `SystemConfig` | `FAIL-CLOSED` | Relatif solid, namun langsung SQLAlchemy dan dilewati jika `is_backtest=True`. |
| 6 | `vix_threshold` | [market_checks.py](file:///D:/monika/src/monika/domain/risk/evaluators/market_checks.py#L88-L141) | Fallback `defensive=25` | `CRITICAL FAIL-OPEN` | L108 baca `self.settings.get("paper_trading")` (bukan `_resolve_is_paper()`): live trading via `trading.paper_trading.enabled: false` salah terbaca sebagai paper -> missing VIX lolos! Stale VIX (>3d) di live dipaksa `25.0 < 30.0` (lolos!); `vix_row.close = NaN` lolos! |
| 7 | `flash_crash_cooldown` | [market_checks.py](file:///D:/monika/src/monika/domain/risk/evaluators/market_checks.py#L82-L86) | Cek `self.flash_crash_detector` | `CRITICAL FAIL-OPEN` | Jika `flash_crash_detector is None` (terjadi di `bootstrap.py:325` dan 18/19 instansiasi `RiskGate`!), diam-diam meloloskan trade! |
| 8 | `sizing_valid` | [execution_checks.py](file:///D:/monika/src/monika/domain/risk/evaluators/execution_checks.py#L307-L339) | Cek `is_valid` + geometri | `CRITICAL FAIL-OPEN` | Arah bukan `"buy"`/`"sell"` (mis. `"LONG"`/`"WAIT"`) jatuh ke `return True`; `take_profit=NaN` lolos; `entry=-1.0, sl=-2.0` (`buy`) lolos! |
| 9 | `lot_size` | [execution_checks.py](file:///D:/monika/src/monika/domain/risk/evaluators/execution_checks.py#L341-L371) | Hardcode `0.001..100` | `PARTIAL` | Tidak memeriksa `spec.min_lot`, `spec.max_lot`, `spec.lot_step` kelipatan broker, maupun `max_lot_per_symbol` pengguna! |
| 10 | `daily_drawdown` | [portfolio_checks.py](file:///D:/monika/src/monika/domain/risk/evaluators/portfolio_checks.py#L214-L413) | Paper ledger / Live MT5 | `CRITICAL FAIL-OPEN` | `profit=NaN` dari MT5 -> `unrealized_pnl=NaN` -> `drawdown_pct=0.0%` (lolos!); `paper.direction == "buy"` case-sensitive (`"BUY"` membalik rugi jadi untung!); `self._mt5 is None` dengan `is_paper=None` (live direct caller) set `unrealized_pnl=0.0`; 0 `asyncio.timeout` pada MT5. |
| 11 | `weekly_drawdown` | [portfolio_checks.py](file:///D:/monika/src/monika/domain/risk/evaluators/portfolio_checks.py#L147-L212) | Closed trades only | `CRITICAL FAIL-OPEN` | **Tidak menghitung unrealized floating loss!** Mengabaikan `self.max_weekly_drawdown_pct` & alias `max_weekly_drawdown_pct`; `pnl_usd=NaN` lolos; `equity=None/0` fallback ke `$10,000` di live. |
| 12 | `max_concurrent_positions` | [execution_checks.py](file:///D:/monika/src/monika/domain/risk/evaluators/execution_checks.py#L487-L534) | Hitung open + pending | `PARTIAL` | Saat `is_paper=True` hanya hitung `PaperTradeRecord` (abaikan `Position(is_paper=True)`); saat `is_paper=None` gabungkan live+paper. |
| 13 | `no_duplicate_symbol` | [execution_checks.py](file:///D:/monika/src/monika/domain/risk/evaluators/execution_checks.py#L536-L683) | Cek `Order`/`Paper`/`Position` | `CRITICAL FAIL-OPEN` | Saat `pair_group_id` terisi, L607 & L611 **melewati cek `Order` dan `PaperTradeRecord`**, memungkinkan duplikat tak terbatas di paper mode! Perbandingan raw `symbol == symbol` gagal mendeteksi alias/suffix (`EURUSD` vs `EURUSDm`). |
| 14 | `portfolio_heat` | [portfolio_checks.py](file:///D:/monika/src/monika/domain/risk/evaluators/portfolio_checks.py#L657-L784) | Jumlahkan SL risk | `CRITICAL FAIL-OPEN` | `pos_dir == "buy"` case-sensitive (`"BUY"` rusak breakeven & ubah profit-lock jadi heat palsu); paper `requested_lot=None` jadi `0.01` lot (undercount heat 20x!); abaikan pending `Order`; `proposed_heat_usd=NaN` lolos; abaikan `self.max_portfolio_heat_pct`. |
| 15 | `weekend_proximity` | [market_checks.py](file:///D:/monika/src/monika/domain/risk/evaluators/market_checks.py#L143-L173) | Hardcode Jumat 21 UTC | `PARTIAL / BUG` | Tidak normalisasi `as_of` ke UTC; tidak sadar DST (musim dingin NY close = 22 UTC); `.rstrip("m")` pada string `.upper()` tidak pernah jalan; hardcode exempt `ETH` abaikan YAML. |
| 16 | `rollover_window` | [market_checks.py](file:///D:/monika/src/monika/domain/risk/evaluators/market_checks.py#L175-L221) | 16:55–17:30 NY | `PARTIAL` | `.rstrip("m")` pada uppercase dead code; hardcode `BTC`/`ETH` tak cek `is_24_7` dari `instrument_identity`. |
| 17 | `post_sl_cooldown` | [execution_checks.py](file:///D:/monika/src/monika/domain/risk/evaluators/execution_checks.py#L685-L741) | Cek `TradeOutcome`/`Paper` | `PARTIAL / BUG` | Lupa `source_strategy_id.is_(None)` untuk `AI_DISCRETIONARY_SLOT` (tidak sinkron dengan `_check_consecutive_losses`); rawan `TypeError` jika SQLite kembalikan naive `closed_at`. |
| 18 | `news_window` | [market_checks.py](file:///D:/monika/src/monika/domain/risk/evaluators/market_checks.py#L223-L403) | Stale limit 8h/12h/60h | `PARTIAL / FAIL-OPEN` | Kalender kosong di paper -> lolos; crypto weekend paper diblokir >12h padahal `stale_limit=60h`; error query `UserPreference` blacklist ditelan (`L374`, fail-open!). |
| 19 | `correlation_exposure` | [portfolio_checks.py](file:///D:/monika/src/monika/domain/risk/evaluators/portfolio_checks.py#L415-L593) | Matrix + loop + USD cap | `CRITICAL FAIL-OPEN` | `same_dir = direction == pos_dir` case-sensitive (`"BUY"` vs `"buy"` dianggap *hedged*! `PROOF 12`); error `DynamicCorrelationMatrix` ditelan (`L544`); `dynamic_correlation.py:127` return `0.0` saat model tak ada; `_get_usd_directional_delta` gagal pada suffix `EURUSDm`; `DynamicCorrelationMatrix` false-fuse pada hedged pairs (`PROOF 15`). |
| 20 | `consecutive_losses` | [execution_checks.py](file:///D:/monika/src/monika/domain/risk/evaluators/execution_checks.py#L69-L181) | Query `PaperTradeRecord` | `CRITICAL FAIL-OPEN` | **Hanya mengkueri `PaperTradeRecord` bahkan dalam LIVE trading** (`L103-130`)! Kerugian live beruntun tidak terhitung; `proposed_sizing=None` pada paper `warn_and_scale` lolos tanpa cek skala. |
| 21 | `data_freshness` | [market_checks.py](file:///D:/monika/src/monika/domain/risk/evaluators/market_checks.py#L55-L80) | Delegasi port | `PARTIAL / DRIFT` | Fail-closed jika port kosong, tapi baca `trading.timeframes` yang tidak ada di YAML (seharusnya `trading.mt5.timeframes`). |
| 22 | `timesfm_expectancy` | [intelligence_checks.py](file:///D:/monika/src/monika/domain/risk/evaluators/intelligence_checks.py#L65-L236) | Query `TimesFMForecast` | `CRITICAL FAIL-OPEN` | Forecast kosong -> lolos (`L131`); `tp=NaN` lolos; `direction` invalid jatuh ke `return True`; `datetime.now(UTC)` langsung; metadata AI `max_hold_hours > 48` & 2 strategi hardcoded bypass gate. |
| 23 | `schmitt_regime` | [market_checks.py](file:///D:/monika/src/monika/domain/risk/evaluators/market_checks.py#L405-L445) | Global singleton | `PARTIAL` | Hanya hitung `Position` (abaikan `PaperTradeRecord` & pending `Order`); jika tak ada yang update global singleton, tetap pada state default. |
| 24 | `macro_regime` | [market_checks.py](file:///D:/monika/src/monika/domain/risk/evaluators/market_checks.py#L447-L551) | Query DXY & Yield | `CRITICAL FAIL-OPEN` | `dxy_val = 100.0` default fail-open saat DB kosong/model tak ada; `RegimeClassifier` fail-open pada `dxy=NaN` (`PROOF 8a`) & `direction="LONG"` (`PROOF 8b`); abaikan YAML `macro_gate_exempt_strategies`; metadata `macro_gate_exempt=True` dari AI bisa bypass gate! |
| 25 | `vpin_toxicity` | [market_checks.py](file:///D:/monika/src/monika/domain/risk/evaluators/market_checks.py#L553-L597) | Query `TechnicalIndicator` | `PARTIAL` | Fail-closed di live jika snapshot hilang, tapi tidak cek `math.isfinite(float(vpin))` (`NaN > 0.75` = `False`!) dan tidak normalisasi broker suffix sebelum cek `VPIN_SYMBOLS`. |
| 26 | `adv_liquidity_floor` | [market_checks.py](file:///D:/monika/src/monika/domain/risk/evaluators/market_checks.py#L599-L666) | Query `PriceOHLCV.volume` | `CRITICAL FAIL-OPEN` | `< 5` bar D1 -> lolos (`L635 -> L666`); **look-ahead bias** (lupa `.where(timestamp <= now)`); **mismatch satuan** (`lots` vs `MT5 tick_volume`); zero-volume CFD tanpa MT5 lolos (`L654`); 0 timeout di `get_spread`. |
| 27 | `copula_tail_risk` | [portfolio_checks.py](file:///D:/monika/src/monika/domain/risk/evaluators/portfolio_checks.py#L786-L880) | Fit Clayton Copula | `CRITICAL FAIL-OPEN` | Fitter tak ada -> lolos (`L822`); `< 30` bar -> lolos (`L837`); hanya cek `Position` (abaikan `PaperTradeRecord`); hanya cek 3 simbol pertama (`active_symbols[:3]`); tanpa guard pembagian nol `c_synced[:-1]`; `lower_tail=NaN` lolos! |
| 28 | `evidence_gate` | [intelligence_checks.py](file:///D:/monika/src/monika/domain/risk/evaluators/intelligence_checks.py#L348-L402) | `EvidenceStore` port | `PARTIAL / BUG` | Fail-closed saat `analysis=None` (membuat `get_current_scorecard()` selalu gagal!); bypass lebar untuk string `ENGINE_*` / `*POI_*` / `"general"` / `"default"`. |
| 29 | `bounded_mandate` | [intelligence_checks.py](file:///D:/monika/src/monika/domain/risk/evaluators/intelligence_checks.py#L404-L451) | In-memory `ApprovalHub` | `CRITICAL FAIL-OPEN` | **Dormant default & pasca-restart** (`L422-423`); DB error -> `open_count=0` fail-open (`L438`); tak oper `leverage`; `validate_mandate` tak cek `max_daily_drawdown_pct` & loloskan `risk_pct=NaN`! |
| 30 | `min_rr_ratio` | [execution_checks.py](file:///D:/monika/src/monika/domain/risk/evaluators/execution_checks.py#L373-L384) | Cek `sizing.rr_ratio` | `FAIL-CLOSED` | Solid secara lokal (cek `None`/finite/`<=0`), namun di `evaluate_proposal` bergantung pada `sl_dist`/`tp_dist` dan membaca `trading.risk` saja (abaikan root `risk`). |
| 31 | `max_spread` | [execution_checks.py](file:///D:/monika/src/monika/domain/risk/evaluators/execution_checks.py#L386-L485) | Live broker spread | `CRITICAL FAIL-OPEN` | Short-circuit `spread_pct <= 0.05%` **membypass `max_spread_points`** pengguna (`PROOF 11`); paper mode fail-open pada missing/disconnected/NaN; 0 timeout broker; hardcode `pip_size` salah untuk XAG/ETH/US500. |
| 32 | `analysis_quality_scores` | [intelligence_checks.py](file:///D:/monika/src/monika/domain/risk/evaluators/intelligence_checks.py#L238-L328) | Hanya jika `analysis!=None` | `PARTIAL / FAIL-OPEN` | Jika `analysis=None`, check **tidak ditambahkan sama sekali** (`risk_gate.py:748`); error pada `unified_calc` ditelan (`L287`) sehingga fallback ke threshold statis yang lebih longgar! |
| 33 | `strategy_factor_exposure` | [portfolio_checks.py](file:///D:/monika/src/monika/domain/risk/evaluators/portfolio_checks.py#L54-L145) | Hanya jika `analysis!=None` | `CRITICAL FAIL-OPEN` | Hanya query `Position` -> **100% mati di paper mode (`PaperTradeRecord`)** & abaikan pending `Order`; scalar config `max_positions_per_factor_family` diabaikan untuk 4 family bawaan (`L91-92`); N+1 query `session.get`. |
| 34 | `modular_risk_registry` | [risk_gate.py](file:///D:/monika/src/monika/domain/risk/risk_gate.py#L230) & `#L777-L795` | `ModularRiskRegistry()` | `BROKEN / UNWIRED` | `RiskGate` membuat instance kosong baru, terputus total dari `ModularRiskRegistry.get_instance()` yang diisi `PluginEngine` (`PROOF 13`). |
| 35 | `evaluate_proposal` & `Invariants` | [risk_gate.py](file:///D:/monika/src/monika/domain/risk/risk_gate.py#L923-L1167) | Admission + Invariants | `CRITICAL FAIL-OPEN` | `DB_RISK_STATE_ERROR` dead code (L999); error `open_pos_list` ditelan (`L1029`); `risk_pct` diambil dari untrusted `proposal.metadata` bukan `lot * pips * pip_val` (`L1122`); `assert_risk_gate_invariants` loloskan `stop_loss=0.0` (`PROOF 7`). |

#### B. Audit Presisi `Decimal` vs `float` & Pembulatan Volume
- `position_sizing.py` menggunakan `Decimal(str(...))` pada perhitungan inti lot (`L649-681`, `L1454-1465`), dan `_round_lots` membulatkan **ke bawah (`ROUND_FLOOR`)** via Rust/Decimal. Namun:
  1. Jarak SL dibulatkan dengan **`ROUND_HALF_UP`** (`L654, L1071`) dan di `calculate()` pip distance juga dibulatkan `ROUND_HALF_UP` (`L1077`) sebelum diubah ke `float` -> jika jarak SL menyusut karena pembulatan, lot naik.
  2. Seluruh field `SizingResult`, `InstrumentSpec`, `PositionEntity`, `OrderEntity`, `TradeProposal`, dan seluruh pembobotan risiko (`risk_pct *= ...`, `notional`, `min_lot_risk_usd`, `actual_risk_usd`) masih menggunakan **`float`**.
  3. `risk_rule_plugin.py:209` (`apply_dynamic_sizing`) menggunakan **`round(lots, 2)`** (membulatkan **ke atas** — melanggar `AGENTS.md §5.5`!) dan hardcode min `0.01` tanpa `spec.lot_step`.
  4. `portfolio_checks.py:728-756` memakai `Decimal` untuk heat per posisi tetapi langsung mengonversi ke `float` (`L756`) dan menjumlahkan dengan `float`.
  5. Nol kasus `Decimal(float_literal)` ditemukan oleh AST scan (semua `Decimal(...)` di Fase 2 membungkus `str(...)` atau konstanta `str`/`int`).

### 3.8 Dimensi A8 — Konkurensi `asyncio`, Siklus Hidup Task & Kebocoran Memori 24/7

**Status: HIGH RISK (40 / 100)**

- **Blocking Disk I/O di Dalam `async def`**: `PendingActionManager.reconcile_at_boot()` ([pending_action.py](file:///D:/monika/src/monika/domain/risk/pending_action.py#L246-L322)) adalah `async def`, namun memanggil `get_unconfirmed_actions()`, `commit_action()`, `fail_action()`, `mark_unconfirmed()` secara sinkron (`open()` + `os.fsync()` + `os.replace()`) langsung di event loop!
- **Hilangnya `asyncio.timeout(...)` pada Panggilan Broker/Callback**: Hampir seluruh panggilan async eksternal di Fase 2 **tidak memiliki timeout**: `position_sizing.py:349,813,1260,1557`, `execution_checks.py:404,415,417`, `market_checks.py:644`, `portfolio_checks.py:316,372`, `verification_engine.py:300,303`, `order_emulator.py:595,603`, `execution_simulator.py:80`, `pending_action.py:263`, `swap_estimator.py:63`. (Satu-satunya yang memakai timeout adalah `risk_gate.py:1508`!) Satu broker IPC hang akan membekukan seluruh pipeline evaluasi risiko.
- **Race Condition Tanpa Lock**:
  - `ClientOrderEmulator._evaluate_tick_for_position()` ([order_emulator.py](file:///D:/monika/src/monika/domain/execution/order_emulator.py#L404-L572)) melepas `self._lock` pada L416 lalu membaca `pos.current_sl` dan menyetel `pos.is_modifying = True` di luar lock (L553) -> dua tick beruntun dapat mengirim **modifikasi SL ganda ke MT5**.
  - `ApprovalHub` ([approval_hub.py](file:///D:/monika/src/monika/domain/risk/approval_hub.py#L378-L643)) hanya memakai `self._lock` di `await_decision()`, **tidak pernah** di `approve()`, `reject()`, `decide()`, atau `create_request()`.
- **Kebocoran Memori 24/7 (*Unbounded Structures*)**:
  - `ApprovalHub._requests`, `_mandates`, `_steer_history` (`approval_hub.py:223-228`) tumbuh tanpa batas/eviction/TTL pruning!
  - `MarketDataBus.has_sufficient_bars()` (`market_data_bus.py:105`) memanggil `self._hub.get_buffer(symbol, timeframe)` yang **mengalokasikan 48KB NumPy + Rust buffer baru** di `RingBufferHub._buffers` (tanpa batas kapasitas!) hanya untuk mengecek keberadaan bar!
- **`CancelledError` Hygiene**: Semua blok `except Exception:` (bukan `BaseException`) di Python 3.14 aman terhadap `asyncio.CancelledError`, namun penutupan coroutine unawaited di `RiskGate.get_current_scorecard()` (`risk_gate.py:1434-1445`) tidak dibungkus `try...finally` (berbeda dari `evaluate()` L766-775).

### 3.9 Dimensi A9 — Keamanan (*Security*), Kriptografi & Kebersihan Rahasia (*Secrets*)

**Status: HIGH RISK (38 / 100)**

- **Ilusi Kriptografi di `ApprovalTransport` & `CryptographicAuditLedger`**:
  - `approval_transport.py` mengklaim *"Tamper-Proof Binding Protocol... preventing MITM tampering, parameter injection, replay attacks, and cross-channel authorization spoofing"*, padahal hanya memakai **SHA-256 tanpa kunci rahasia (unkeyed hash)** — siapa pun yang mengubah payload dapat menghitung ulang digest sah dalam 1 baris! Selain itu, `verify_binding(..., now=None)` memakai `decision.decided_at` yang dikontrol pengirim untuk cek kedaluwarsa (`L204`).
  - `crypto_audit_ledger.py` juga unkeyed SHA-256 chain (dapat dihitung ulang seluruhnya oleh penyerang lokal) dan di Windows (`L159-163`) diam-diam mengabaikan kegagalan `msvcrt.locking` (`except OSError: pass`).
- **Cacat Keamanan `BoundedMandate` & `ApprovalHub`**:
  - `BoundedMandate.compute_signature()` (`approval_hub.py:190-193`) memakai `SHA-256(json + secret)` bukan `HMAC-SHA256`, membandingkan dengan `==` bukan `hmac.compare_digest` (`L196`), dan **tidak menandatangani field `status`** (sehingga status `revoked` dapat diubah kembali ke `active` tanpa merusak signature!).
  - `_get_mandate_secret()` (`approval_hub.py:46-47`) mengecek `os.getenv("MONIKA_PAPER_TRADING")` bukan `settings.yaml`, sehingga mode live via YAML tanpa env var tetap auto-generate keyfile di disk alih-alih fail-closed.
  - Token approval memakai `os.urandom(4).hex()` (`approval_hub.py:315`) = hanya 32-bit entropi.
- **Injection / Bypass via Metadata AI (`Plane 1 -> Plane 2`)**:
  - `TradeProposal` (`extra="allow"`, tidak `frozen=True`), `RiskGate._evaluate_internal` (`analysis.action="close"`), `RiskGate._evaluate_proposal_internal` (`proposal.metadata["risk_pct"]`), `FortressAdmissionValidator` (`metadata["is_backtest"]`, `metadata["runner"]`), `market_checks.py:520` (`metadata["macro_gate_exempt"]`), dan `intelligence_checks.py:94` (`metadata["max_hold_hours"]`) semuanya mempercayai metadata yang berasal dari Plane 1 untuk melonggarkan/membypass pagar Plane 2!

### 3.10 Dimensi A10 — Skema Database & Konsistensi Transaksional

**Status: HIGH SMELL (42 / 100)**

- **Transaksi Liar & Mutasi di Dalam Read-Session**:
  - `RiskGate.evaluate()` (`L398, L425`) saat `session is None` atau concurrent task membuka `db_mod.get_read_session()`, lalu memanggil `self._log_verdict()` (`session.add()` + `session.flush()`, L1222-1223) dan `_check_not_paused()` (`session.commit()`, L214, L243) — mencampur operasi tulis & commit ke dalam sesi baca!
  - `RiskGate.update_risk_state()`, `pause_trading()`, `resume_trading()`, `sync_risk_override_from_db()` memanggil `await session.commit()` langsung di dalam Domain Layer, mematahkan batasan transaksi atomik `UnitOfWorkPort` dan rawan `database is locked` pada SQLite WAL!
- **Ketidakcocokan Tipe / Asumsi Kolom ORM**:
  - `PaperTradeRecord.volume` (`trading.py:506`) fallback ke `0.01` saat `requested_lot` NULL, mengacaukan `_check_total_portfolio_heat` di `portfolio_checks.py:721-756`.
  - `_check_post_loss_cooldown` (`execution_checks.py:718,734`) mengurangkan aware `clock.now()` dengan kolom `closed_at` tanpa menormalisasi timezone (SQLite sering mengembalikan naive `datetime`).
  - N+1 query di `_check_strategy_factor_exposure` (`portfolio_checks.py:110`), `_check_daily_drawdown` paper loop (`portfolio_checks.py:301-313`: hingga 4 query `PriceOHLCV` + 1 query `AssetAnalysis` per open paper trade!), `_check_total_portfolio_heat` (`portfolio_checks.py:745`), dan `_check_copula_tail_risk` (`portfolio_checks.py:841-850`).

### 3.11 Dimensi A11 — Ergonomi Pemilik Awam, Observabilitas & Kejujuran Metrik

**Status: POOR (40 / 100)**

- **Metrik Drawdown Palsu di Dashboard/Telegram/CLI (`risk_gate.py:1524`)**: `get_current_risk_state()` mengembalikan `"current_drawdown_pct": risk_row.current_drawdown` — padahal `RiskState.current_drawdown` menyimpan **nilai dolar USD** (`update_risk_state` L1254-1255), bukan persentase! Kerugian `-$250` pada akun `$10.000` (`-2.5%`) ditampilkan kepada pemilik sebagai **`-250%` drawdown**!
- **Scorecard Inspeksi Risiko Selalu Merah Palsu (`risk_gate.py:1373-1457`)**: `get_current_scorecard()` menyebut *"22-poin"* (padahal 27), memakai `dummy_sizing` ber-math salah (`0.01` pada EURUSD = 100 pip tapi ditulis `sl_distance_pips=20.0`), dan memanggil `_check_evidence_gate(session, symbol)` tanpa `analysis` yang **pasti gagal** (`"analysis is missing"`), membuat pemilik melihat status risiko gagal setiap saat.
- **`resume_trading()` Berbohong Bahwa Kill-Switch Sudah Dibersihkan (`risk_gate.py:1370`)**: Mencatat log *"KillSwitch cleared"* padahal `data/kill_switch.flag` di disk tidak dihapus, sehingga seluruh order tetap ditolak tanpa penjelasan mengapa `/resume` tidak bekerja.

### 3.12 Dimensi A12 — Kejujuran & Kualitas *Test Suite* Terkait

**Status: POOR (46 / 100)**

- **Suite Test Fase 2 Gagal di `main` (Non-Deterministik Jam Dinding)**: `pytest tests/domain tests/risk tests/execution -q -m "not live and not network"` gagal (`1 failed, 551 passed, 2 warnings`). [test_hybrid_phase_ab_gates.py](file:///D:/monika/tests/risk/test_hybrid_phase_ab_gates.py#L644) gagal dengan `KeyError: 'EURUSD'` karena berjalan pada pukul 23 UTC di luar jam aktif `6-22 UTC` tanpa mock `clock`. Total ditemukan **29 file test** yang memakai `datetime.now()` tanpa injeksi `clock`.
- **Ketergantungan Mock Berlebihan (41 File Test dengan >= 10 `MagicMock`/`AsyncMock`)**:
  - `tests/execution/test_application_execution_full_coverage.py`: **528 mocks** dalam 9 fungsi test!
  - `tests/risk/test_domain_risk_full_coverage.py`: **120 mocks** dalam 10 fungsi test!
  - `tests/risk/test_risk_gate.py`: **45 mocks**; `tests/risk/test_calendar_freshness.py`: **27 mocks**.
  - `tests/risk/test_execution_fortress_hardening.py` memicu `RuntimeWarning: coroutine 'AsyncMockMixin._execute_mock_call' was never awaited` pada `position_sizing.py:477` — error mock yang diam-diam ditelan oleh `except Exception` di kode produksi!
- **Polusi Kode Produksi untuk Mengakali Mock**: `PositionEntity.from_orm()` (`position.py:80-101`) dan `RiskGate.evaluate()`/`evaluate_proposal()` (`risk_gate.py:415,880,1484-1496`) memuat cabang khusus mendeteksi `MagicMock`/`AsyncMock`!
- **Titik Buta Pengujian (0 Test Coverage & Nol Property-Based Testing untuk Bug Inti)**:
  - **3 file Fase 2 memiliki 0 test**: `entities/snapshots.py`, `entities/trade_trigger.py`, `market/usd_strength_proxy.py`.
  - Tidak ada satupun tes `hypothesis` atau uji batas yang menguji: `direction="BUY"` kapital pada `PositionSizer`, `avg_atr=NaN`, `stop_loss=0.0` pada `assert_risk_gate_invariants`, TP terbalik & tiket hilang pada `EvidenceFirstVerifier`, `analysis.action="close"` pada `RiskGate.evaluate`, `group_caps` pada `PortfolioOptimizer`, `swap_mode=0`, atau `STRONG_DOLLAR_EXPANSION` pada `PlaybookScreener` — itulah sebabnya ke-16 bug kritis ini lolos dengan 551 test hijau!


---

## 4. Daftar Temuan Lengkap (*Exhaustive Findings Ledger*)

Total **33 temuan forensik** yang terverifikasi langsung pada kode sumber (`HEAD af9193e8`) dan diperkuat oleh **16 bukti eksekusi langsung (`PROOF 1`–`PROOF 16`)**, diurutkan dari keparahan tertinggi hingga terendah: **13 `CRITICAL`**, **10 `HIGH`**, **6 `MEDIUM`**, dan **4 `LOW`**.

---

### 4.1 Temuan `CRITICAL` (13 Temuan — Blokir Total Live Capital)

#### `[F2-CRIT-01]` Kemurnian Domain Palsu: 5 Penyelundupan `importlib`, 34 Import `sqlalchemy`, Injeksi ORM `bind_module_models` & `RiskGate.data_provider()` Mati (0 Caller)
- **Tingkat Keparahan & Dimensi**: `CRITICAL | Dimensi A1, A2 & A3`
- **Lokasi Eksak**:
  - [models_resolver.py](file:///D:/monika/src/monika/domain/models_resolver.py#L1-L102)
  - [risk_gate.py](file:///D:/monika/src/monika/domain/risk/risk_gate.py#L232-L238), [risk_gate.py](file:///D:/monika/src/monika/domain/risk/risk_gate.py#L397-L426), [risk_gate.py](file:///D:/monika/src/monika/domain/risk/risk_gate.py#L868-L892)
  - [playbook_screener.py](file:///D:/monika/src/monika/domain/market/playbook_screener.py#L211-L216)
  - [execution_checks.py](file:///D:/monika/src/monika/domain/risk/evaluators/execution_checks.py#L12-L29), [portfolio_checks.py](file:///D:/monika/src/monika/domain/risk/evaluators/portfolio_checks.py#L12-L35), [market_checks.py](file:///D:/monika/src/monika/domain/risk/evaluators/market_checks.py#L10-L24), [intelligence_checks.py](file:///D:/monika/src/monika/domain/risk/evaluators/intelligence_checks.py#L10-L18), [position_sizing.py](file:///D:/monika/src/monika/domain/risk/position_sizing.py#L17-L24), [portfolio_correlation_gate.py](file:///D:/monika/src/monika/domain/risk/portfolio_correlation_gate.py#L12-L25)
  - [ports.py](file:///D:/monika/src/monika/domain/risk/ports.py#L25-L178), [bootstrap.py](file:///D:/monika/src/monika/application/bootstrap.py#L405-L410), [models.py](file:///D:/monika/src/monika/infrastructure/database/models.py#L235-L240)
- **Bukti Kode & Akar Masalah (*Root Cause*)**:
  1. `lint-imports` lulus `5 kept, 0 broken` secara semu karena tidak melacak panggilan dinamis `importlib.import_module("monika.infrastructure.database.db")` di `risk_gate.py:397, 424, 868, 889` dan `importlib.import_module("monika.infrastructure.storage.playbook_catalog_repository")` di `playbook_screener.py:212`, serta `.importlinter` tidak melarang pustaka `sqlalchemy` di dalam `monika.domain`.
  2. Sebanyak **34 import langsung `sqlalchemy`** dan **154 operasi SQL/ORM** tersebar di 8 file domain (`risk_gate.py`, 4 evaluator, `position_sizing.py`, `portfolio_correlation_gate.py`, `usd_strength_proxy.py`).
  3. [models_resolver.py](file:///D:/monika/src/monika/domain/models_resolver.py#L46-L93) menyuntikkan kelas ORM SQLAlchemy (`RiskState`, `Position`, `Order`, `PaperTradeRecord`, `AssetAnalysis`, `PriceOHLCV`, dll.) langsung ke dalam `globals()` modul domain lewat `bind_module_models()` (total **75 pemanggilan**). Registrasi model hanya terjadi sebagai efek samping impor `infrastructure/database/models.py:235-240` (bukan eksplisit di `bootstrap.py`), dan `clear_registered_models()` (`L89-93`) hanya membersihkan `_MODEL_REGISTRY` tanpa membersihkan referensi basi yang sudah disuntikkan ke `_BOUND_MODULE_GLOBALS` (risiko kebocoran lintas-test dan *stale class* saat reload).
  4. Padahal antarmuka bersih `RiskDataProviderProtocol` (17 metode) di [domain/risk/ports.py](file:///D:/monika/src/monika/domain/risk/ports.py#L25-L178) dan implementasinya `SqlAlchemyRiskRepository` di [risk_repository.py](file:///D:/monika/src/monika/infrastructure/database/repositories/risk_repository.py#L1-L350) **sudah dibuat dan didaftarkan di `bootstrap.py:405`**, tetapi `RiskGate.data_provider()` (`risk_gate.py:232-238`) memiliki **0 caller di seluruh codebase** — refactor berhenti tepat sebelum benar-benar memutus SQLAlchemy dari `RiskGate`!
- **Dampak bagi Pemilik (Bahasa Awam) & Dampak Teknis/Finansial**:
  - **Bahasa Awam**: "Benteng Risiko" yang seharusnya terisolasi dan mudah diuji ternyata masih menancap langsung ke database dan hard disk lewat pintu belakang tersembunyi. Jika skema database berubah atau koneksi database melambat/macet, seluruh perhitungan keselamatan trading ikut retak atau diam-diam meloloskan order.
  - **Teknis/Finansial**: Mustahil menjalankan simulasi/backtest *pure-domain* tanpa database SQLAlchemy; memicu N+1 query, mutasi DB di dalam read-session, dan membypass penjagaan arsitektur CI (`lint-imports`).
- **Blueprint Perbaikan Konkret (*Actionable Remediation Plan*)**:
  1. Migrasikan seluruh 154 kueri SQLAlchemy di `risk_gate.py`, `evaluators/*.py`, `position_sizing.py`, `portfolio_correlation_gate.py`, dan `usd_strength_proxy.py` agar membaca data secara eksklusif melalui `RiskDataProviderProtocol` / `MarketDataPort` yang diinjeksi lewat konstruktor (`__init__`), bukan mengambil `session` SQLAlchemy langsung.
  2. Hapus seluruh 5 panggilan `importlib.import_module("monika.infrastructure...")` di `risk_gate.py` dan `playbook_screener.py` (injeksi `PlaybookCatalogPort` ke konstruktor `PlaybookScreener`).
  3. Setelah migrasi port selesai, hapus `src/monika/domain/models_resolver.py` sepenuhnya serta hapus blok registrasi efek samping di `infrastructure/database/models.py:235-240`.
  4. Tambahkan larangan `sqlalchemy` pada `.importlinter` dan tambahkan skrip AST CI (`scripts/check_domain_purity.py`) untuk memblokir `importlib`, `sqlalchemy`, dan `open()` di `src/monika/domain/`.

---

#### `[F2-CRIT-02]` Bypass Total 35 Cek `RiskGate` (Termasuk Kill-Switch & Ekuitas `$0`) via `analysis.action="close"` + `account_equity=NaN`
- **Tingkat Keparahan & Dimensi**: `CRITICAL | Dimensi A7 & A9`
- **Lokasi Eksak**:
  - [risk_gate.py](file:///D:/monika/src/monika/domain/risk/risk_gate.py#L492-L505) (Asymmetric exit pass-through)
  - [risk_gate.py](file:///D:/monika/src/monika/domain/risk/risk_gate.py#L530-L539) (`account_equity=NaN` bypass)
- **Bukti Kode & Akar Masalah (*Root Cause*)**:
  1. Di `RiskGate._evaluate_internal()` (`L492-505`), kondisi *asymmetric exit pass-through* dievaluasi **sebelum** pengecekan kill-switch, ekuitas, maupun arah order:
     ```python
     req_action = str(getattr(request, "action", "") or "").lower()
     if req_action in ("close", "exit", "flatten") or str(getattr(analysis, "action", "") or "").lower() in ("close", "exit", "flatten"):
         return RiskVerdict(approved=True, checks_passed=["asymmetric_exit_pass_through"], ...)
     ```
     Artinya, jika payload `analysis` (yang berasal dari Plane 1 / LLM) memiliki atribut `action="close"` meskipun order yang diajukan berarah **`direction="BUY"`** dengan **`account_equity=0.0`** dan kill-switch aktif, `RiskGate` langsung menyetujui pembukaan posisi baru!
  2. **Bukti Eksekusi Langsung (`PROOF 10`)**:
     `RiskGate.evaluate(direction="BUY", equity=0.0, analysis=SimpleNamespace(action="close"))` -> **`approved=True, checks_passed=['asymmetric_exit_pass_through']`**.
  3. Di `L534`, pengecekan ekuitas live hanya menulis `if account_equity is None or account_equity <= 0:`. Di Python, `float("nan") <= 0` bernilai `False`, sehingga `account_equity=float("nan")` lolos tanpa ditolak `live_equity_unavailable`!
- **Dampak bagi Pemilik (Bahasa Awam) & Dampak Teknis/Finansial**:
  - **Bahasa Awam**: AI atau bug payload dapat "menyamar" sebagai perintah tutup posisi agar bisa membuka transaksi baru dengan melewati tombol darurat (kill-switch), batas kerugian harian, dan seluruh 35 pagar pengaman benteng risiko.
  - **Teknis/Finansial**: Pelanggaran absolut ADR-002 (*Mechanical Fortress non-bypassable*) dan AGENTS.md §1 (*Fail-closed*). Memungkinkan pembukaan posisi baru saat saldo $0, saat `kill_switch.flag` aktif, atau saat data ekuitas broker rusak (`NaN`).
- **Blueprint Perbaikan Konkret (*Actionable Remediation Plan*)**:
  1. Batasi *asymmetric exit pass-through* **HANYA** jika tipe intent order yang eksplisit dan tervalidasi di Plane 2 adalah penutupan posisi (`request.intent == OrderIntent.CLOSE_POSITION` AND `request.position_ticket is not None` AND `direction` berlawanan dengan posisi yang benar-benar terbuka di broker). **Dilarang keras** membaca `analysis.action` dari objek analisis AI untuk memutus jalur `RiskGate`.
  2. Ubah validasi `account_equity` pada `L534` (dan seluruh input numerik: `entry`, `sl`, `tp`, `spread`, `atr`) menjadi `if account_equity is None or not math.isfinite(float(account_equity)) or float(account_equity) <= 0: reject("live_equity_unavailable")`.
  3. Tambahkan unit test dan simulasi penolakan untuk skenario `direction="BUY" + analysis.action="close"`, `account_equity=NaN`, dan `account_equity=Inf`.

---

#### `[F2-CRIT-03]` `PositionSizer` Meloloskan SL/TP Terbalik saat `direction="BUY"`, `calculate_by_atr(NaN)` Meledak 100 Lot, Unknown Symbol Jadi Forex 100k, Cent Double-Divide & Live Fallback `$10,000`
- **Tingkat Keparahan & Dimensi**: `CRITICAL | Dimensi A7`
- **Lokasi Eksak**:
  - [position_sizing.py](file:///D:/monika/src/monika/domain/risk/position_sizing.py#L637-L646), [position_sizing.py](file:///D:/monika/src/monika/domain/risk/position_sizing.py#L1054-L1063) (Case-sensitive direction)
  - [position_sizing.py](file:///D:/monika/src/monika/domain/risk/position_sizing.py#L1478-L1498) (`calculate_by_atr(NaN)` -> 100 lots)
  - [position_sizing.py](file:///D:/monika/src/monika/domain/risk/position_sizing.py#L1332-L1338), [instruments.py](file:///D:/monika/src/monika/domain/risk/instruments/instruments.py#L220-L246) (Unknown symbol fallback)
  - [position_sizing.py](file:///D:/monika/src/monika/domain/risk/position_sizing.py#L352-L398), [position_sizing.py](file:///D:/monika/src/monika/domain/risk/position_sizing.py#L686-L695) (Cent overwrite & double-divide)
  - [position_sizing.py](file:///D:/monika/src/monika/domain/risk/position_sizing.py#L377-L395), [position_sizing.py](file:///D:/monika/src/monika/domain/risk/position_sizing.py#L1563-L1567) (Live `$10,000` equity fabrication)
- **Bukti Kode & Akar Masalah (*Root Cause*)**:
  1. **Bug Case-Sensitivity (`PROOF 1`)**: Baik `calculate_with_session()` (`L637-646`) maupun `calculate()` (`L1054-1063`) menulis `if direction == "buy": ... elif direction == "sell": ...` **tanpa `.lower()`**. Padahal `TradeProposal`, `OrderEntity`, `OrderCreator`, dan `PlaybookTriggerSignal` seluruhnya memproduksi huruf kapital `"BUY"` / `"SELL"`! Akibatnya, cabang validasi geometri SL/TP dan R:R dilewati 100%.
     - **Bukti Eksekusi (`PROOF 1`)**: `PositionSizer.calculate(direction="BUY", entry=1.10, sl=1.12, tp=1.05, equity=10000)` -> **`is_valid=True, recommended_lots=0.05, rejections=[]`** (BUY dengan SL di atas entry dan TP di bawah entry diloloskan!).
  2. **Ledakan Lot pada `ATR=NaN` (`PROOF 2`)**: Di `calculate_by_atr()` (`L1478`), kode melakukan `if not math.isfinite(avg_atr) or avg_atr <= 0: avg_atr = 1e-6`, sehingga pembagian `risk_usd / (1e-6 * ...)` meledak hingga batas atas `max_lot`.
     - **Bukti Eksekusi (`PROOF 2`)**: `calculate_by_atr("EURUSD", 10000, avg_atr=float("nan"))` -> **`lots=100.0` (100 lot penuh = $10 juta eksposur nosional dari data NaN!)**.
  3. **Fallback Simbol Tak Dikenal ke Forex (`PROOF 3`)**: `_get_instrument_spec_dynamic()` (`L1332-1338`) memanggil `get_instrument_spec()`, yang selalu mengembalikan `InstrumentSpec(pip_size=0.0001, pip_value_usd=10.0, contract_size=100000, max_lot=100.0)` untuk simbol apa pun yang tidak terdaftar — membuat guard `if spec is None:` di `L1337-1338` menjadi *dead code* yang tak pernah tercapai.
     - **Bukti Eksekusi (`PROOF 3`)**: `_get_instrument_spec_dynamic("TOTALLY_FAKE_ASSET_XYZ")` -> mengembalikan Forex `contract_size=100000, max_lot=100.0` alih-alih menolak.
  4. **Kerusakan Akuntansi Akun Cent (`L352, L397, L686-693`)**: `is_cent` yang dideteksi dari MT5 pada `L352` ditimpa ulang secara buta oleh flag config di `L686-688`; lebih fatal lagi, jika config mengaktifkan `is_cent`, ekuitas sudah dibagi 100 pada `L397` lalu `min_lot_risk_usd` dibagi 100 lagi pada `L693` (*double-division* = kesalahan batas risiko 100x lipat!).
  5. **Fabrikasi Ekuitas `$10,000` di Mode Live (`L377-395, L1563-1567`)**: Ketika broker MT5 gagal merespons atau tidak tersedia, `calculate_with_session()` dan `calculate_lot_size()` diam-diam mengasumsikan saldo `$10,000` bahkan ketika berjalan pada akun live (jika akun asli hanya `$500`, ukuran lot menjadi **20x terlalu besar**!).
- **Dampak bagi Pemilik (Bahasa Awam) & Dampak Teknis/Finansial**:
  - **Bahasa Awam**: Mesin pengukur ukuran transaksi dapat salah hitung secara ekstrem: membuka transaksi 100 lot saat data indikator error (`NaN`), meloloskan Stop Loss dan Take Profit yang posisinya terbalik total, atau menghitung ukuran lot seolah-olah modal Anda `$10.000` padahal saldo asli jauh lebih kecil.
  - **Teknis/Finansial**: Risiko *margin call* instan dalam 1 transaksi (pelanggaran langsung AGENTS.md §1 & §5.5).
- **Blueprint Perbaikan Konkret (*Actionable Remediation Plan*)**:
  1. Normalisasi `direction = direction.strip().lower()` di awal setiap metode sizing dan tolak keras (`is_valid=False`) jika `direction not in ("buy", "sell")`.
  2. Di `calculate_by_atr()`, ubah `if not math.isfinite(avg_atr) or avg_atr <= 0:` menjadi `return Decimal("0.0")` / reject *fail-closed* (hapus konstanta `1e-6`).
  3. Ubah `get_instrument_spec()` di `instruments.py` agar mengembalikan `None` (atau memunculkan `UnknownInstrumentError`) untuk simbol yang tidak dikenali alih-alih mengembalikan fallback Forex; wajibkan broker spec dinamis atau registrasi eksplisit.
  4. Hapus penimpaan `is_cent` di `L686-688` dan pastikan konversi cent ke USD hanya terjadi di **satu tempat** (lapisan normalisasi ekuitas) tanpa pembagian ganda pada `min_lot_risk_usd`.
  5. Hapus seluruh fallback `equity = 10000.0` di mode live (`L377-395`, `L1563-1567`); jika ekuitas broker gagal diambil atau tidak finite/`<=0`, kembalikan `SizingResult(is_valid=False, recommended_lots=0.0, rejections=["live_equity_unavailable"])`.

---

#### `[F2-CRIT-04]` `EvidenceFirstVerifier` Meloloskan TP Terbalik & Menganggap Tiket Hilang di Broker sebagai `verified=True` (Plus Mismatch Tipe `PositionData` vs `dict`)
- **Tingkat Keparahan & Dimensi**: `CRITICAL | Dimensi A3 & A7`
- **Lokasi Eksak**:
  - [verification_engine.py](file:///D:/monika/src/monika/domain/execution/verification_engine.py#L162-L195) (`abs(tp - entry)`, `confidence=NaN`)
  - [verification_engine.py](file:///D:/monika/src/monika/domain/execution/verification_engine.py#L256-L266) (`quote_age_seconds=None/NaN`)
  - [verification_engine.py](file:///D:/monika/src/monika/domain/execution/verification_engine.py#L293-L361) (`post_execution_reconciliation` tanpa `else` untuk `matched is None` + mismatch tipe `PositionData`)
  - [broker_plugin.py](file:///D:/monika/src/monika/domain/execution/broker_plugin.py#L150-L162) (`get_open_positions() -> List[PositionData]`)
- **Bukti Kode & Akar Masalah (*Root Cause*)**:
  1. **TP Terbalik Lolos (`PROOF 5`)**: Di `pre_trade_assertions()` (`L162-177`), kalkulasi jarak TP memakai `tp_dist = abs(take_profit - entry_price)` tanpa memverifikasi sisi arah (untuk `BUY`, TP wajib `> entry`; untuk `SELL`, TP wajib `< entry`).
     - **Bukti Eksekusi (`PROOF 5`)**: `BUY` dengan `entry=1.10, sl=1.095, tp=1.08` -> **`passed=True, violations=[]`**.
  2. **Tiket Hilang / Gagal Rekonsiliasi Dilaporkan Terverifikasi (`PROOF 6`)**: Di `post_execution_reconciliation()` (`L293-361`), kode mencari posisi dengan tiket yang cocok. Pertama, `L308` memfilter `if isinstance(p, dict)` padahal kontrak `BrokerPlugin.get_open_positions()` mengembalikan `List[PositionData]` (dataclass, bukan `dict`!) sehingga `matched` **selalu `None`** untuk plugin broker yang patuh kontrak. Kedua, saat `matched is None`, tidak ada blok `else: issues.append("ticket_not_found")`!
     - **Bukti Eksekusi (`PROOF 6`)**: `post_execution_reconciliation(ticket=999999)` terhadap daftar posisi kosong (atau berisi `PositionData`) -> **`verified=True, issues=[]`**!
  3. **Celah NaN & Paper Mode**: `confidence=float("nan")` lolos cek `confidence < min_confidence` (`L193`); `quote_age_seconds=None` atau `NaN` lolos cek staleness (`L262`); mode paper melewati pemeriksaan Stop Loss apabila kunci `"sl"`/`"stop_loss"` tidak ada di dict (`L353`); dan parameter `max_risk_per_trade_pct` (`L35`) tidak pernah dicek di mana pun.
- **Dampak bagi Pemilik (Bahasa Awam) & Dampak Teknis/Finansial**:
  - **Bahasa Awam**: Sistem "verifikasi bukti pasca-eksekusi" yang seharusnya memastikan order benar-benar masuk ke broker dan punya Stop Loss justru melaporkan "AMAN & TERVERIFIKASI" meskipun order tersebut hilang dari broker atau Stop Loss-nya gagal terpasang.
  - **Teknis/Finansial**: Posisi *naked* (tanpa SL) atau *phantom order* lolos tanpa memicu alarm atau *emergency close*, dan mematahkan keandalan rekonsiliasi pasca-eksekusi.
- **Blueprint Perbaikan Konkret (*Actionable Remediation Plan*)**:
  1. Di `pre_trade_assertions()`, wajibkan `math.isfinite` untuk seluruh harga, volume, `confidence`, dan `quote_age_seconds`; untuk `BUY` wajibkan `sl < entry < tp`, untuk `SELL` wajibkan `tp < entry < sl`. Terapkan juga pengecekan `max_risk_per_trade_pct`.
  2. Di `post_execution_reconciliation()`, dukung baik objek `PositionData` (akses atribut `getattr`) maupun `dict` melalui helper normalisasi tunggal, dan **wajib fail-closed** ketika `matched is None`: `issues.append(f"Position ticket {ticket} not found at broker")`, `verified=False`.
  3. Wajibkan eksistensi SL yang valid (`> 0` dan sisi arah benar) pada mode live MAUPUN paper (jangan lewatkan ketika key `"sl"` kosong).

---

#### `[F2-CRIT-05]` `assert_risk_gate_invariants` Meloloskan Order Tanpa Stop-Loss (`stop_loss=0.0`), `DB_RISK_STATE_ERROR` Dead Code & `InvariantRegistry` Menelan Kegagalan
- **Tingkat Keparahan & Dimensi**: `CRITICAL | Dimensi A4 & A7`
- **Lokasi Eksak**:
  - [risk_gate_invariant.py](file:///D:/monika/src/monika/domain/risk/invariants/risk_gate_invariant.py#L58-L135)
  - [registry.py](file:///D:/monika/src/monika/domain/risk/invariants/registry.py#L40-L85)
  - [risk_gate.py](file:///D:/monika/src/monika/domain/risk/risk_gate.py#L989-L1035), [risk_gate.py](file:///D:/monika/src/monika/domain/risk/risk_gate.py#L1180-L1200)
- **Bukti Kode & Akar Masalah (*Root Cause*)**:
  1. **Bug Falsy `0.0` pada Invarian Stop Loss (`PROOF 7`)**: Di `risk_gate_invariant.py:58-71`:
     ```python
     sl = p_dict.get("stop_loss") or p_dict.get("sl")
     if entry is not None and sl is not None:
         ... # seluruh cek geometri & R:R
     ```
     Karena `0.0` bernilai *falsy* di Python, `stop_loss=0.0` dievaluasi menjadi `None`, sehingga blok `if entry is not None and sl is not None:` dilewati seluruhnya! Selain itu, tidak ada guard `math.isfinite` pada `entry`/`sl`/`tp` (`L76-119`), `current_drawdown_pct` default ke `0.0` bila hilang (`L130`), dan `max_drawdown_limit` default `3.0%` bertentangan dengan `4.0%` di `RiskGate` & `PRD.md`.
     - **Bukti Eksekusi (`PROOF 7`)**: `assert_risk_gate_invariants(stop_loss=0.0)` -> **LOLOS TANPA EXCEPTION**.
  2. **Handler Fail-Closed `DB_RISK_STATE_ERROR` adalah 100% Dead Code (`risk_gate.py:989-1035, 1186`)**: Di `evaluate_proposal()`, kode menangkap error DB dengan kode `DB_RISK_STATE_ERROR` untuk fail-closed. Namun fungsi pembantu `_get_risk_state()` (`L1186-1200`) membungkus kueri DB dalam `except Exception: return None`! Akibatnya exception DB tidak pernah merambat ke caller, dan `current_dd_pct` jatuh ke `0.0` (*fail-open*). Hal yang sama terjadi pada `L1029` ketika kueri `open_pos_list` gagal -> mengembalikan `[]` (*fail-open*).
  3. **`InvariantRegistry` Menelan Exception Invarian**: Di `registry.py`, eksekusi invarian menangkap `Exception` dan hanya mencatat log alih-alih menghentikan eksekusi secara paksa pada pelanggaran kritis.
- **Dampak bagi Pemilik (Bahasa Awam) & Dampak Teknis/Finansial**:
  - **Bahasa Awam**: "Sabuk pengaman terakhir" yang diklaim selalu memblokir transaksi tanpa Stop Loss ternyata melepas kuncinya tepat ketika Stop Loss bernilai nol (`0.0`). Dan saat database rusak, sistem mengira kerugian Anda hari ini 0% dan posisi terbuka 0, lalu tetap mengizinkan trading.
  - **Teknis/Finansial**: Pelanggaran langsung ADR-002 Invarian #1 (setiap posisi wajib ber-SL) dan AGENTS.md §1 (*Fail-closed on DB failure*).
- **Blueprint Perbaikan Konkret (*Actionable Remediation Plan*)**:
  1. Ganti seluruh pola `d.get("a") or d.get("b")` di `risk_gate_invariant.py` dengan helper `first_not_none(d, "stop_loss", "sl")`; wajibkan `sl is not None and math.isfinite(sl) and sl > 0` dan `entry is not None and math.isfinite(entry) and entry > 0` — jika gagal, **wajib raise `InvariantViolationError`**.
  2. Hilangkan `except Exception: return None` di `RiskGate._get_risk_state()` dan `except Exception: open_pos_list = []` di `L1029`; propagasikan error DB agar `DB_RISK_STATE_ERROR` benar-benar menolak trade secara fail-closed.
  3. Pastikan `InvariantRegistry.verify_all()` me-re-raise `InvariantViolationError` untuk semua invarian kelas `CRITICAL` (jangan ditelan ke log).

---

#### `[F2-CRIT-06]` Celah *Fail-Open* Masif pada 4 Evaluator `RiskGate`: Consecutive Losses Live Buta, Spread Short-Circuit 0,05%, VIX Stale Fallback, Daily/Weekly DD & ADV Look-Ahead
- **Tingkat Keparahan & Dimensi**: `CRITICAL | Dimensi A7 & A10`
- **Lokasi Eksak**:
  - [execution_checks.py](file:///D:/monika/src/monika/domain/risk/evaluators/execution_checks.py#L103-L130) (`_check_consecutive_losses` hanya query `PaperTradeRecord`)
  - [execution_checks.py](file:///D:/monika/src/monika/domain/risk/evaluators/execution_checks.py#L400-L485) (`_check_max_spread` short-circuit `<= 0.0005` & paper fail-open)
  - [market_checks.py](file:///D:/monika/src/monika/domain/risk/evaluators/market_checks.py#L80-L150) (`_check_flash_crash_cooldown`, `_check_vix_threshold` salah path YAML & stale fallback `25.0`)
  - [market_checks.py](file:///D:/monika/src/monika/domain/risk/evaluators/market_checks.py#L625-L666) (`_check_adv_liquidity` look-ahead, `<5` bars fail-open, units mismatch)
  - [portfolio_checks.py](file:///D:/monika/src/monika/domain/risk/evaluators/portfolio_checks.py#L147-L413) (`_check_weekly_drawdown` abaikan unrealized + live `$10k`; `_check_daily_drawdown` NaN profit & case-sensitive `paper.direction`)
- **Bukti Kode & Akar Masalah (*Root Cause*)**:
  1. **`_check_consecutive_losses` Mati 100% di Akun Live (`execution_checks.py:103-130`)**: Kueri hanya membaca tabel `PaperTradeRecord`, tidak pernah membaca tabel `Position` / `TradeHistory` live. Pada akun uang asli, kehilangan beruntun 10x berturut-turut tetap dihitung `0`!
  2. **`_check_max_spread` Short-Circuit Membatalkan Batas User (`execution_checks.py:472-481`, `PROOF 11`)**: Sebelum membandingkan `spread_pts > max_spread`, kode memiliki jalan pintas `if spread_pct <= 0.0005: return True`.
     - **Bukti Eksekusi (`PROOF 11`)**: EURUSD spread **45 points** (`0.00045` = `0.041% <= 0.05%`) terhadap batas ketat user `max_spread_points={"EURUSD": 10.0}` -> **`passed=True, msg='ok'`** (4,5x di atas batas user tetap lolos!). Selain itu pada mode paper, broker terputus atau spread `NaN` lolos diam-diam (`L400-459`).
  3. **`_check_vix_threshold` Salah Baca Config & Stale Fallback Selalu Lolos (`market_checks.py:108, 131`)**: Membaca `settings.get("paper_trading")` di root alih-alih `trading.paper_trading.enabled` (melalui `_resolve_is_paper()`), sehingga mode live yang dikonfigurasi lewat YAML dianggap mode paper (fail-open). Lebih parah, jika data VIX basi (`> 3 hari`), kode menimpa nilainya menjadi **`25.0`**, padahal ambang tolak adalah `30.0` — data VIX basi selalu dianggap aman!
  4. **`_check_daily_drawdown` & `_check_weekly_drawdown` (`portfolio_checks.py:147-413`)**:
     - Di `_check_daily_drawdown`: jika `mt5_profit` bernilai `NaN`, perbandingan `dd >= max_dd` menjadi `False` (fail-open); di cabang paper, `paper.direction == "buy"` *case-sensitive* sehingga record dengan `"BUY"` membalik tanda PnL (rugi dihitung untung!); ketika `is_paper=None` dan MT5 mati, cek lolos.
     - Di `_check_weekly_drawdown`: sepenuhnya mengabaikan kerugian mengambang (*unrealized floating PnL*), mengabaikan atribut `self.max_weekly_drawdown_pct`, dan mengasumsikan ekuitas live `$10,000` jika broker tidak mengirim saldo.
  5. **`_check_adv_liquidity` (`market_checks.py:625-666`)**: Meloloskan order ketika bar D1 `< 5`; memiliki **look-ahead bias** (kueri `PriceOHLCV` tanpa filter `timestamp <= now`); dan membandingkan `lots` (satuan kontrak) secara langsung melawan `tick_volume` MT5 (jumlah perubahan tick, bukan volume lot/dollar!).
  6. **`_check_flash_crash_cooldown` (`market_checks.py:84`)**: Langsung `return True` saat `self.flash_crash_detector is None` — kondisi default pada `bootstrap.py:325` dan 18/19 tempat pembuatan `RiskGate`!
- **Dampak bagi Pemilik (Bahasa Awam) & Dampak Teknis/Finansial**:
  - **Bahasa Awam**: Enam perisai penting (rem kalah beruntun, rem spread melebar saat berita, rem kepanikan pasar VIX, rem kerugian harian/mingguan, rem flash crash, dan rem likuiditas) masing-masing punya lubang menganga yang tetap menyetujui transaksi tepat ketika kondisi pasar sedang paling berbahaya.
  - **Teknis/Finansial**: Berpotensi mengalami *drawdown* melampaui batas harian/mingguan, tereksekusi pada *spread* berita 45+ points, dan terus membuka transaksi beruntun saat strategi sedang hancur di akun live.
- **Blueprint Perbaikan Konkret (*Actionable Remediation Plan*)**:
  1. `_check_consecutive_losses`: pisahkan kueri berdasarkan `_resolve_is_paper()` — jika live, hitung dari posisi/transaksi tertutup live (`Position` / `ClosedTrade` via `RiskDataProviderProtocol`).
  2. `_check_max_spread`: hapus short-circuit `spread_pct <= 0.0005` sebelum pengecekan `max_spread_points`; wajibkan spread finite `>= 0` pada live & paper (fail-closed jika quote hilang/NaN).
  3. `_check_vix_threshold`: gunakan `_resolve_is_paper()`; jika VIX basi `> 3 hari` atau `None`/`NaN` pada mode live, **tolak (fail-closed)** alih-alih menyetel `25.0`.
  4. `_check_daily_drawdown` & `_check_weekly_drawdown`: normalisasi `.lower()` pada arah posisi paper, tambahkan guard `math.isfinite`, masukkan unrealized PnL pada weekly DD, baca `self.max_weekly_drawdown_pct`, dan hapus fallback live `$10,000`.
  5. `_check_adv_liquidity`: tambahkan `timestamp <= clock.now()`, konversi ke satuan nosional USD yang konsisten (bukan membandingkan lot vs tick count), dan fail-closed pada mode live bila data bar `< 5`.
  6. Pasang `flash_crash_detector` secara wajib di `bootstrap.py` dan jadikan ketiadaan detector di mode live sebagai fail-closed / startup fatal error.

---

#### `[F2-CRIT-07]` `ModularRiskRegistry` Putus Total (Instansiasi Lokal Bukan Singleton) + 19 Instansiasi Split-Brain `RiskGate` Tanpa `mt5_client`/`flash_crash_detector`
- **Tingkat Keparahan & Dimensi**: `CRITICAL | Dimensi A3, A6 & A7`
- **Lokasi Eksak**:
  - [risk_gate.py](file:///D:/monika/src/monika/domain/risk/risk_gate.py#L228-L231) (`self.modular_risk_registry = ModularRiskRegistry()`)
  - [risk_rule_plugin.py](file:///D:/monika/src/monika/domain/risk/risk_rule_plugin.py#L90-L120) (`ModularRiskRegistry.get_instance()`)
  - [engine.py](file:///D:/monika/src/monika/application/plugins/engine/engine.py#L504-L512) (Mendaftarkan plugin ke `.get_instance()`)
  - [bootstrap.py](file:///D:/monika/src/monika/application/bootstrap.py#L325-L410) (1 dari 19 instansiasi `RiskGate(...)` yang tidak seragam)
- **Bukti Kode & Akar Masalah (*Root Cause*)**:
  1. **Putus Koneksi Plugin Risiko (`PROOF 13`)**: `PluginEngine` (`application/plugins/engine/engine.py:507`) mendaftarkan seluruh plugin `IRiskRulePlugin` ke singleton global `ModularRiskRegistry.get_instance()`. Namun `RiskGate.__init__` (`risk_gate.py:230`) membuat objek kosong baru `self.modular_risk_registry = ModularRiskRegistry()`!
     - **Bukti Eksekusi (`PROOF 13`)**: `RiskGate().modular_risk_registry is ModularRiskRegistry.get_instance()` -> **`False`**. Seluruh aturan risiko berbasis plugin **100% diabaikan di produksi**.
  2. **19 Instansiasi Split-Brain `RiskGate`**: Pemindaian lintas `src/monika/` menemukan **19 panggilan `RiskGate(...)` terpisah** (di `bootstrap.py`, `builder.py`, `execution_service.py`, `risk_gate_node.py`, `routes/trading_endpoints/risk.py`, dll.). Mayoritas dari 19 instansiasi tersebut tidak menyuntikkan `mt5_client`, `flash_crash_detector`, `event_bus`, atau `data_provider`, dan masing-masing memegang state in-memory tersendiri (`_cached_overrides`, `_consecutive_losses`, dll.) sehingga Dashboard melihat state berbeda dari Execution Pipeline!
- **Dampak bagi Pemilik (Bahasa Awam) & Dampak Teknis/Finansial**:
  - **Bahasa Awam**: Sistem memiliki 19 "pos satpam" berbeda yang tidak saling berbicara — satpam di jalur eksekusi bisa jadi tidak terhubung ke detektor flash crash atau broker MT5, sementara aturan keamanan tambahan (plugin) yang dipasang tidak pernah dilihat oleh satpam mana pun.
  - **Teknis/Finansial**: Hilangnya koherensi *Mechanical Fortress* (ADR-002), matinya proteksi flash crash dan plugin risiko secara senyap.
- **Blueprint Perbaikan Konkret (*Actionable Remediation Plan*)**:
  1. Injeksi `modular_risk_registry: ModularRiskRegistry | None = None` ke `RiskGate.__init__`, dengan default `modular_risk_registry or ModularRiskRegistry.get_instance()`.
  2. Tetapkan **satu-satunya** instance `RiskGate` di composition root (`bootstrap.py`) dengan seluruh dependensi lengkap (`mt5_client`, `flash_crash_detector`, `data_provider`, `modular_risk_registry`, `clock`, `settings`) dan wajibkan semua 18 caller lain mengambilnya melalui DI `ServiceContainer` (bukan `RiskGate()` ad-hoc).

---

#### `[F2-CRIT-08]` Kehancuran Matematika Korelasi & Optimisasi Portofolio: `PortfolioOptimizer` Hancurkan Semua Sector Caps, Case-Sensitive `BUY` vs `buy`, False-Fuse Hedged Pairs & Missing-Model `0.0`
- **Tingkat Keparahan & Dimensi**: `CRITICAL | Dimensi A7`
- **Lokasi Eksak**:
  - [portfolio_optimizer.py](file:///D:/monika/src/monika/domain/risk/portfolio_optimizer.py#L400-L408) (`adjusted_caps` menaikkan batas sektor!)
  - [portfolio_checks.py](file:///D:/monika/src/monika/domain/risk/evaluators/portfolio_checks.py#L568-L580) (`same_dir = direction == pos_dir` case-sensitive)
  - [correlation_matrix.py](file:///D:/monika/src/monika/domain/risk/correlation_matrix.py#L112-L130) (`edge_density` menghitung hedge sebagai contagion)
  - [dynamic_correlation.py](file:///D:/monika/src/monika/domain/market/dynamic_correlation.py#L75-L95) (Fallback `0.0` jika model hilang)
  - [portfolio_correlation_gate.py](file:///D:/monika/src/monika/domain/risk/portfolio_correlation_gate.py#L65-L68), [portfolio_correlation_gate.py](file:///D:/monika/src/monika/domain/risk/portfolio_correlation_gate.py#L150-L225)
- **Bukti Kode & Akar Masalah (*Root Cause*)**:
  1. **`PortfolioOptimizer.solve_turnover_aware()` Menghancurkan Semua Sector Caps (`PROOF 4`)**: Pada `L402-405`, kode menulis:
     ```python
     adjusted_caps[grp] = max(adjusted_caps.get(grp, 1.0), float(np.sum(asset_bounds[idx])))
     ```
     Karena default `adjusted_caps.get(grp, 1.0)` adalah `1.0` dan fungsi `max()` justru **mengambil nilai terbesar**, batas sektor `group_caps={"USD_MAJORS": 0.40}` otomatis dinaikkan dan dilanggar!
     - **Bukti Eksekusi (`PROOF 4`)**: Dengan `group_caps={"USD_MAJORS": 0.40}` pada 3 pair USD major, alokasi hasil optimizer mencapai **`0.5997`** (50% melebihi batas!). Tambahan: seluruh kelas `PortfolioOptimizer` (L90-537) punya **0 caller produksi**; docstring L19 mengklaim adanya solver ke-5 (*Maximum Diversification Ratio*) yang tidak pernah ada di kode; `solve_mean_variance` mengembalikan `converged=True` meski SLSQP gagal; dan `US30`/`USTEC` jatuh ke grup `"OTHER"`.
  2. **Case-Sensitivity Membalik Korelasi Jadi Hedge (`PROOF 12a/12b`)**: Di `portfolio_checks.py:573`, `same_dir = direction == pos_dir` membandingkan string tanpa `.lower()`.
     - **Bukti Eksekusi (`PROOF 12a/12b`)**: `direction="buy"` vs posisi terbuka `"buy"` mendeteksi risiko korelasi **`2.90 > 1.0`** (DITOLAK). Namun `direction="BUY"` (format standar `TradeProposal`) vs posisi `"buy"` mengevaluasi `same_dir=False` (`actual_direction_factor=-0.5`), sehingga eksposur ganda pada pair berkorelasi tinggi justru dihitung sebagai **lindung nilai (hedge) yang menurunkan risiko**!
  3. **False-Fuse pada Posisi Terlindung Nilai (`PROOF 15`)**: Di `correlation_matrix.py:119`, `edge_density = len(correlated_pairs) / total_possible_edges` turut menghitung pasangan bertipe `"hedge_reduction"` sebagai sisi penularan (*contagion edge*).
     - **Bukti Eksekusi (`PROOF 15`)**: Portofolio yang ter-hedge sempurna (`portfolio_heat=0.0`) tetap memicu **`status='fused', is_fused=True, edge_density=1.0`**!
  4. **Fail-Open Korelasi ke `0.0`**: `dynamic_correlation.py` mengembalikan korelasi `0.0` (dianggap 100% independen) jika model statistik belum dilatih/hilang; `portfolio_correlation_gate.py:209-223, 292, 320` menelan error ke `[]` / `0.0`, melewati `Position` paper bila ada 1 `PaperTradeRecord` (`L155`), dan `_get_usd_directional_delta()` (`L65-68`) gagal pada simbol berakhiran broker seperti `EURUSDm`.
- **Dampak bagi Pemilik (Bahasa Awam) & Dampak Teknis/Finansial**:
  - **Bahasa Awam**: Pengaman anti-taruhan ganda (misalnya beli EURUSD, GBPUSD, dan AUDUSD bersamaan yang semuanya sebenarnya bertaruh melemahnya Dolar AS) salah mengira taruhan ganda tersebut saling melindungi hanya karena perbedaan huruf besar `"BUY"` vs `"buy"`.
  - **Teknis/Finansial**: Konsentrasi eksposur USD tersembunyi 3x–5x melampaui batas risiko portofolio saat terjadi pergerakan mendadak DXY/CPI/NFP.
- **Blueprint Perbaikan Konkret (*Actionable Remediation Plan*)**:
  1. Di `portfolio_checks.py:573`, normalisasi `direction.strip().lower() == pos_dir.strip().lower()`.
  2. Di `correlation_matrix.py:119`, filter hanya edge yang menambah risiko (`pair["type"] != "hedge_reduction"`) saat menghitung `edge_density`.
  3. Di `portfolio_correlation_gate.py`, gunakan `canonical_symbol()` untuk membuang suffix broker (`EURUSDm` -> `EURUSD`), gabungkan seluruh posisi aktif tanpa memutus dengan `if not exposures:`, dan fail-closed pada kegagalan kueri DB.
  4. Di `dynamic_correlation.py`, kembalikan fallback konservatif (korelasi default berbasis mata uang bersama atau fail-closed flag) alih-alih `0.0`.
  5. Konsolidasikan `portfolio_optimizer.py` (perbaiki bug `min()` pada `group_caps`, perbaiki status `converged`, perbaiki grup indeks `US30`/`USTEC`, atau arsipkan jika memang tidak pernah dipakai di produksi).

---

#### `[F2-CRIT-09]` `evaluate_proposal()` Percaya `metadata.risk_pct` dari AI + `TradeProposal` Mutable & Bypass Pagar Plane 2 via Metadata Plane 1
- **Tingkat Keparahan & Dimensi**: `CRITICAL | Dimensi A7 & A9`
- **Lokasi Eksak**:
  - [risk_gate.py](file:///D:/monika/src/monika/domain/risk/risk_gate.py#L1122-L1155) (`metadata["risk_pct"]` & `SizingResult(is_valid=True)` palsu)
  - [trade_proposal.py](file:///D:/monika/src/monika/domain/risk/trade_proposal.py#L25-L75), [trade_proposal.py](file:///D:/monika/src/monika/domain/risk/trade_proposal.py#L195-L245) (Mutable model, `extra="allow"`, skala `confluence_score`, bypass `is_backtest`/`runner`)
  - [market_checks.py](file:///D:/monika/src/monika/domain/risk/evaluators/market_checks.py#L518-L535) (`metadata["macro_gate_exempt"]`)
  - [intelligence_checks.py](file:///D:/monika/src/monika/domain/risk/evaluators/intelligence_checks.py#L90-L105) (`metadata["max_hold_hours"]`)
- **Bukti Kode & Akar Masalah (*Root Cause*)**:
  1. **`TradeProposal` Klaim Immutabel tapi Mutable (`PROOF 14`)**: Docstring `trade_proposal.py:27` menyatakan objek ini *Immutable*, namun `model_config` hanya menyetel `extra="allow"` **tanpa `frozen=True`**.
     - **Bukti Eksekusi (`PROOF 14`)**: Setelah validasi awal berhasil, mutasi `tp.lot_size = 9999.0; tp.stop_loss = 0.0` berhasil tanpa error! Selain itu, `confluence_score` memakai skala `0–100` (`L37`) berbeda dari seluruh codebase (`0–20`), dan `account_equity`/`free_margin`/`spread_pips`/`confidence_override` tidak diperiksa `math.isfinite`.
  2. **Percaya Angka Risiko dari Proposal (`risk_gate.py:1122-1155`)**: `evaluate_proposal()` membaca `proposal.metadata.get("risk_pct")` tanpa menghitung ulang risiko aktual dari `lot_size * sl_pips * pip_value / equity`, lalu menyusun `SizingResult(is_valid=True)` secara artifisial untuk diumpankan ke evaluator berikutnya!
  3. **Bypass Pagar Plane 2 Lewat Metadata Plane 1**: `FortressAdmissionValidator` (`trade_proposal.py:72, 201, 241`) melewati pengecekan staleness & R:R apabila `metadata["is_backtest"]` atau `metadata["runner"]` diset; `market_checks.py:520` melewati macro gate via `metadata["macro_gate_exempt"]`; dan `intelligence_checks.py:94` melonggarkan batas waktu tahan via `metadata["max_hold_hours"]`.
- **Dampak bagi Pemilik (Bahasa Awam) & Dampak Teknis/Finansial**:
  - **Bahasa Awam**: "AI mengusulkan, Benteng Mekanis memutuskan" dilanggar — AI atau modul perantara bisa menuliskan label kecil di metadata seperti `"risk_pct": 0.1` atau `"macro_gate_exempt": true` padahal ukuran lot aslinya mempertaruhkan 20% saldo, dan Benteng Risiko langsung percaya begitu saja.
  - **Teknis/Finansial**: Kebocoran batas kepercayaan (*trust boundary violation*) antara Plane 1 (non-deterministik) dan Plane 2 (deterministik).
- **Blueprint Perbaikan Konkret (*Actionable Remediation Plan*)**:
  1. Tambahkan `frozen=True` dan `extra="forbid"` pada `TradeProposal` (`ConfigDict(frozen=True, extra="forbid")`), selaraskan skala `confluence_score` ke `0–20`, dan tambahkan validator `math.isfinite` untuk seluruh field numerik.
  2. Di `RiskGate.evaluate_proposal()`, hitung ulang `risk_usd` dan `risk_pct` secara deterministik melalui `PositionSizer` / `position_math` dari `lot_size`, `entry`, `sl`, dan `equity` broker — **tolak** jika melampaui batas risiko; dilarang membaca `metadata["risk_pct"]`.
  3. Cabut seluruh flag bypass berbasis metadata (`is_backtest`, `runner`, `macro_gate_exempt`, `max_hold_hours`) dari `TradeProposal` dan evaluator; mode simulasi/backtest wajib dikontrol hanya melalui konstruktor konfigurasi Plane 2 yang eksplisit dan imutabel.

---

#### `[F2-CRIT-10]` `BracketOptimizer` Membypass Fail-Closed dengan Membalik & Mensintesis SL/TP Terbalik/Nol Secara Diam-Diam
- **Tingkat Keparahan & Dimensi**: `CRITICAL | Dimensi A6 & A7`
- **Lokasi Eksak**:
  - [bracket_optimizer.py](file:///D:/monika/src/monika/domain/execution/bracket_optimizer.py#L105-L123)
  - [bracket_optimizer.py](file:///D:/monika/src/monika/domain/execution/bracket_optimizer.py#L170-L180)
- **Bukti Kode & Akar Masalah (*Root Cause*)**:
  - Alih-alih menolak order yang memiliki Stop Loss `<= 0` atau posisi SL/TP terbalik sesuai kontrak `PRD.md` FR-3.4 dan `ADR-002` (*Fail-closed on malformed geometry*), `BracketOptimizer` secara diam-diam:
    1. Membalik/menggeser SL/TP yang berada di sisi salah (`L105-123`) agar "terlihat valid".
    2. Mensintesis SL baru dari `ATR` / persentase default ketika `stop_loss == 0` atau hilang (`L173-176`).
  - Ini menyembunyikan bug parah atau halusinasi harga dari strategi/LLM di hulu dan menghasilkan order live dengan level risiko yang tidak pernah diminta ataupun dihitung ulang ukurannya oleh `PositionSizer`.
- **Dampak bagi Pemilik (Bahasa Awam) & Dampak Teknis/Finansial**:
  - **Bahasa Awam**: Jika AI atau strategi mengalami error dan mengirim angka Stop Loss yang terbalik atau nol, modul ini diam-diam "mengarang" angka Stop Loss sendiri lalu tetap meneruskan order, bukan membatalkannya.
  - **Teknis/Finansial**: Jarak SL berubah pasca-sizing -> rasio risiko aktual terhadap modal meleset dari batas `RiskGate`, melanggar `AGENTS.md §1`.
- **Blueprint Perbaikan Konkret (*Actionable Remediation Plan*)**:
  1. Hapus seluruh logika "auto-flip" dan "auto-synthesize SL" di `bracket_optimizer.py:105-123, 170-180`.
  2. Apabila `sl <= 0`, non-finite, atau berada di sisi yang salah terhadap `entry`/`direction`, segera kembalikan status penolakan eksplisit (`BracketValidationError` / `valid=False`).
  3. Jika `BracketOptimizer` memperketat/menggeser level untuk pembulatan tick size broker, wajibkan pembulatan konservatif dan verifikasi ulang terhadap batas risiko `PositionSizer`.

---

#### `[F2-CRIT-11]` `PendingActionManager.reconcile_at_boot()` Menandai Order Live sebagai `FAILED` saat Broker Error/Disconnect + Blocking `fsync` di `async def` + Bug `nonce=""`
- **Tingkat Keparahan & Dimensi**: `CRITICAL | Dimensi A1, A7 & A8`
- **Lokasi Eksak**:
  - [pending_action.py](file:///D:/monika/src/monika/domain/risk/pending_action.py#L31-L38) (Path relatif `.runtime/pending_orders`)
  - [pending_action.py](file:///D:/monika/src/monika/domain/risk/pending_action.py#L98-L244) (Blocking `open`/`fsync`/`os.replace` dalam Domain)
  - [pending_action.py](file:///D:/monika/src/monika/domain/risk/pending_action.py#L246-L322) (`reconcile_at_boot` menandai `FAILED` saat broker exception >120s, bug `nonce=""`, bug `modify`/`close` vs `"sell"`)
- **Bukti Kode & Akar Masalah (*Root Cause*)**:
  1. **Risiko Order Ganda / Posisi Yatim Piatu (`L246-322`)**: Pada `async def reconcile_at_boot()`, jika pemanggilan broker untuk mengecek posisi yang tertunda gagal dengan `Exception` (misalnya MT5 sedang reconnect) dan umur pending action `> 120` detik, kode menandainya sebagai **`FAILED`**! Padahal order tersebut bisa saja **sudah terisi (FILLED)** di server broker, sehingga sistem akan menganggap posisi tidak ada atau mencoba mengirim order ulang (melanggar keras AGENTS.md §5.5!).
  2. **Bug `nonce=""` (`L280-290`)**: Pencocokan komentar order menggunakan substring `if nonce in comment:`. Jika `nonce` kosong `""`, `"" in comment` selalu `True` untuk posisi mana pun di broker!
  3. **Bug Arah pada `modify`/`close`**: Aksi `modify` dan `close` dibandingkan terhadap literal `"sell"`, mengacaukan klasifikasi rekonsiliasi.
  4. **Blocking I/O di Event Loop Async & Path Relatif**: Memanggil `open()`, `os.fsync()`, dan `os.replace()` secara sinkron langsung dari dalam `async def` (`L98-244`) dengan path relatif `.runtime/pending_orders` (`L31`) yang bergantung pada CWD proses dan melanggar aturan Domain Purity + `AGENTS.md §5.4`.
- **Dampak bagi Pemilik (Bahasa Awam) & Dampak Teknis/Finansial**:
  - **Bahasa Awam**: Jika internet/VPS sempat putus 2 menit saat restart, bot bisa salah menyimpulkan order gagal padahal sebenarnya sudah tereksekusi di broker — berisiko membuka posisi ganda atau membiarkan posisi live berjalan tanpa pengawasan.
  - **Teknis/Finansial**: Pelanggaran langsung aturan rekonsiliasi broker `AGENTS.md §5.5` dan pemblokiran *event loop* async (mengganggu responsivitas kill-switch & heartbeat EA).
- **Blueprint Perbaikan Konkret (*Actionable Remediation Plan*)**:
  1. Saat broker mengembalikan error/timeout di `reconcile_at_boot()`, **DILARANG** menandai state `FAILED` — pertahankan status **`AMBIGUOUS_RECONCILE_REQUIRED`** dan aktifkan *trading halt* hingga rekonsiliasi broker berhasil dikonfirmasi.
  2. Wajibkan `nonce` non-empty minimal 16 karakter alfanumerik (tolak jika kosong) dan cocokkan secara presisi (`token == nonce` bukan substring kosong).
  3. Pindahkan persistensi WAL file ke adapter `infrastructure/storage/pending_action_store.py` (di belakang `PendingActionStorePort`) menggunakan path absolut dari `RuntimePaths` dan `await asyncio.to_thread(...)` + `asyncio.timeout(...)`.

---

#### `[F2-CRIT-12]` `RegimeClassifier` Fail-Open pada `dxy=NaN` & `direction="LONG"` + `PlaybookScreener` Salah Klasifikasi `STRONG_DOLLAR_EXPANSION` sebagai `ALIGNED` untuk BUY & Fallback `ATR=1.0`
- **Tingkat Keparahan & Dimensi**: `CRITICAL | Dimensi A7`
- **Lokasi Eksak**:
  - [regime_classifier.py](file:///D:/monika/src/monika/domain/macro/regime_classifier.py#L58-L70), [regime_classifier.py](file:///D:/monika/src/monika/domain/macro/regime_classifier.py#L145-L160)
  - [playbook_screener.py](file:///D:/monika/src/monika/domain/market/playbook_screener.py#L285-L318) (Fallback `ATR=1.0`)
  - [playbook_screener.py](file:///D:/monika/src/monika/domain/market/playbook_screener.py#L1214-L1228) (`"expansion"` mendahului `"strong_dollar"`)
- **Bukti Kode & Akar Masalah (*Root Cause*)**:
  1. **Fail-Open Makro pada `NaN` & `"LONG"` (`PROOF 8a/8b`)**:
     - Di `regime_classifier.py:61`: `dxy_val = float(dxy) if dxy > 0 else 100.0`. Karena `float("nan") > 0` adalah `False`, input `dxy=NaN` (atau `<= 0`) diam-diam disetel ke `100.0` (`NEUTRAL`) sehingga meloloskan order!
     - Di `regime_classifier.py:149`: `if dir_clean != "buy": return True`. Segala input selain `"buy"` — termasuk `"LONG"` atau string rusak — langsung diloloskan!
     - **Bukti Eksekusi (`PROOF 8a/8b`)**: `dxy=NaN` -> `regime=NEUTRAL, allowed=True`; `direction="LONG"` pada rezim hostile `dxy=105, real_yield=2.5` -> **`allowed=True`**!
  2. **Salah Klasifikasi Rezim Makro di `PlaybookScreener` (`PROOF 9`)**: Di `playbook_screener.py:1216-1225`, pengecekan substring `"expansion" in r` dijalankan pada `L1217` **sebelum** `"strong_dollar" in r` pada `L1219`.
     - **Bukti Eksekusi (`PROOF 9`)**: `PlaybookScreener._create_signal(..., direction="BUY", ..., macro_regime="STRONG_DOLLAR_EXPANSION")` -> **`macro_alignment="ALIGNED"`** (padahal rezim Strong Dollar seharusnya berlawanan/`COUNTER` dengan BUY pada EURUSD/XAUUSD!).
  3. **Fallback `compute_atr()` = `1.0` (`playbook_screener.py:293, 304, 312`)**: Ketika data candle kurang atau rusak, `compute_atr` mengembalikan `1.0`. Pada EURUSD (`price=1.08`), Stop Loss `entry - 1.5 * ATR` menghasilkan **harga Stop Loss negatif (`-0.42`)**!
- **Dampak bagi Pemilik (Bahasa Awam) & Dampak Teknis/Finansial**:
  - **Bahasa Awam**: Ketika Dolar AS sedang menguat tajam dan seharusnya melarang sinyal beli emas/euro, sistem justru menandainya "SEJALAN (ALIGNED)". Jika data Dolar AS rusak, sistem menganggap pasar "NETRAL" dan tetap mengizinkan trading.
  - **Teknis/Finansial**: Mendorong sinyal counter-macro dengan keyakinan tinggi dan membangkitkan geometri SL negatif/rusak.
- **Blueprint Perbaikan Konkret (*Actionable Remediation Plan*)**:
  1. Di `domain/macro/regime_classifier.py`: wajibkan `math.isfinite(dxy) and dxy > 0` dan `math.isfinite(real_yield)` — jika tidak, kembalikan `MacroRegime.UNKNOWN` dengan `allowed=False` (fail-closed); normalisasi `"long" -> "buy"`, `"short" -> "sell"` dan tolak keras nilai arah tak dikenal.
  2. Di `playbook_screener.py:1216-1225`: cocokkan enum/string eksak (`STRONG_DOLLAR_EXPANSION` diperiksa sebelum `EXPANSION`) menggunakan lookup table eksplisit, bukan substring `in`.
  3. Hapus fallback `return 1.0` di `compute_atr()`; kembalikan `None` dan batalkan pembuatan sinyal saat ATR tidak dapat dihitung secara valid.

---

#### `[F2-CRIT-13]` Enam Spesifikasi Instrumen Bertabrakan (Selisih 10x–1000x `contract_size` untuk ETH/US500/Equity CFD; `SOLUSD` Jadi Forex; `swap_mode=0` Jadi Points)
- **Tingkat Keparahan & Dimensi**: `CRITICAL | Dimensi A2 & A7`
- **Lokasi Eksak**:
  - [instruments.py](file:///D:/monika/src/monika/domain/risk/instruments/instruments.py#L1-L246)
  - [broker_plugin.py](file:///D:/monika/src/monika/domain/execution/broker_plugin.py#L165-L235) (`ETHUSD`, `US500`, Equity CFD)
  - [instrument_identity.py](file:///D:/monika/src/monika/domain/market/instrument_identity.py#L40-L150) (`SOLUSD` -> `FOREX`, `"CENT"` suffix)
  - [swap_estimator.py](file:///D:/monika/src/monika/domain/market/swap_estimator.py#L60-L80) (`swap_mode=0` dipaksa jadi `1`)
  - [playbook_screener.py](file:///D:/monika/src/monika/domain/market/playbook_screener.py#L60-L120), [order_emulator.py](file:///D:/monika/src/monika/domain/execution/order_emulator.py#L50-L90), [execution_checks.py](file:///D:/monika/src/monika/domain/risk/evaluators/execution_checks.py#L430-L465)
- **Bukti Kode & Akar Masalah (*Root Cause*)**:
  1. Terdapat **6 definisi terpisah** untuk `pip_size`, `contract_size`, `digits`, dan `asset_class` di dalam `src/monika/domain/` yang saling bertentangan:
     - `broker_plugin.py` vs `risk/instruments/instruments.py`: **`contract_size` untuk `ETHUSD` dan `US500` berbeda 10x lipat**, sementara **Equity CFD berbeda hingga 1000x lipat**!
     - `order_emulator.py` menetapkan pair JPY = `2 digits` sedangkan standar broker 5-digit & `instruments.py` adalah `3 digits` (kesalahan pembulatan SL 10x lipat).
     - `instrument_identity.py` mengklasifikasikan `SOLUSD` (kripto) sebagai **`FOREX`** (karena panjang 6 huruf berakhiran `USD`), serta aturan pemangkasan suffix `"CENT"` rawan merusak nama simbol atau salah mendeteksi tipe akun.
  2. **Bug `swap_mode=0` (`PROOF 16`)**: Di `swap_estimator.py:66`:
     ```python
     swap_mode = int(info.get("swap_mode", 1) or 1)
     ```
     Di MT5, `swap_mode=0` berarti `SYMBOL_SWAP_MODE_DISABLED` (bebas swap / Islamic account). Karena `0` adalah *falsy*, operator `or 1` mengubahnya secara paksa menjadi mode `1` (points)!
     - **Bukti Eksekusi (`PROOF 16`)**: `estimate_swap(info={"swap_mode": 0, "swap_long": -10.0, ...})` -> mengembalikan **`-30.0` alih-alih `0.0`**!
- **Dampak bagi Pemilik (Bahasa Awam) & Dampak Teknis/Finansial**:
  - **Bahasa Awam**: Setiap bagian program memegang "buku kamus instrumen" berbeda-beda — akibatnya ukuran kontrak kripto, indeks saham AS, atau saham bisa meleset 10x hingga 1.000x lipat antara modul perhitungan risiko dan modul eksekusi, dan akun bebas-swap tetap dihitung kena biaya swap.
  - **Teknis/Finansial**: Distorsi katastrofik pada *position sizing*, *margin calculation*, *portfolio heat*, dan *PnL estimation*.
- **Blueprint Perbaikan Konkret (*Actionable Remediation Plan*)**:
  1. Tetapkan **Satu Sumber Kebenaran (*Single Source of Truth*)** di `domain/risk/instruments/instruments.py` (dengan sinkronisasi wajib dari spesifikasi live broker MT5 saat runtime) dan hapus ke-5 tabel duplikat di `broker_plugin.py`, `playbook_screener.py`, `order_emulator.py`, `execution_checks.py`, serta `instrument_identity.py`.
  2. Perbaiki klasifikasi kripto di `instrument_identity.py` dengan daftar eksplisit token kripto (`BTC`, `ETH`, `SOL`, `XRP`, `ADA`, `DOGE`, `BNB`, dll.) sebelum fallback 6-karakter Forex.
  3. Di `swap_estimator.py:66`, ubah menjadi `raw_mode = info.get("swap_mode"); swap_mode = 1 if raw_mode is None else int(raw_mode)`, dan kembalikan `0.0` secara eksplisit saat `swap_mode == 0`.

---

### 4.2 Temuan `HIGH` (10 Temuan — Risiko Operasional, Keamanan & Reliabilitas Tinggi)

#### `[F2-HIGH-01]` Ilusi Kriptografi & Cacat `BoundedMandate` / `ApprovalHub` / `ApprovalTransport` (Unkeyed SHA-256, `status` Tidak Ditandatangani, Dormant Pasca-Restart, Race & Memory Leak)
- **Tingkat Keparahan & Dimensi**: `HIGH | Dimensi A1, A8 & A9`
- **Lokasi Eksak**:
  - [approval_hub.py](file:///D:/monika/src/monika/domain/risk/approval_hub.py#L40-L85), [approval_hub.py](file:///D:/monika/src/monika/domain/risk/approval_hub.py#L220-L355), [approval_hub.py](file:///D:/monika/src/monika/domain/risk/approval_hub.py#L510-L680)
  - [approval_transport.py](file:///D:/monika/src/monika/domain/risk/approval_transport.py#L1-L115)
  - [crypto_audit_ledger.py](file:///D:/monika/src/monika/domain/risk/crypto_audit_ledger.py#L1-L249)
- **Bukti Kode & Akar Masalah (*Root Cause*)**:
  1. **Ilusi Kriptografi & Cacat Integritas**:
     - `approval_transport.py` mengklaim proteksi *tamper-proof anti-MITM* hanya memakai hash `SHA-256` tanpa kunci rahasia (*unkeyed*) — siapa pun yang memodifikasi payload dapat menghitung ulang hash yang valid dalam 1 mikrodetik.
     - `BoundedMandate` (`approval_hub.py:220-265`) memakai `hashlib.sha256` alih-alih `hmac.new(..., digestmod="sha256")`, membandingkan digest dengan `==` alih-alih `hmac.compare_digest()`, **tidak menyertakan field `status`** ke dalam payload tanda tangan (mandat `REVOKED` dapat diubah kembali jadi `ACTIVE` tanpa merusak signature!), dan memiliki token approval hanya `os.urandom(4).hex()` (32-bit entropi = mudah di-brute-force).
     - `BoundedMandate.allows_trade()` meloloskan `risk_pct=NaN` & `leverage=NaN` (perbandingan `NaN > limit` adalah `False`), tidak pernah menegakkan field `max_daily_drawdown_pct`, dan jika proses di-restart, mandat hanya disimpan di RAM (dormant/hilang).
     - `_get_mandate_secret()` (`approval_hub.py:46-47`) membaca `os.getenv("MONIKA_PAPER_TRADING")` bukan `settings.yaml`, sehingga mode live via YAML tanpa env var tetap auto-generate keyfile di disk secara lokal (yang juga melanggar Domain Purity via `open()`/`chmod()` di `L51-64`).
  2. **Race Condition & Memory Leak**: `ApprovalHub.approve()`, `reject()`, dan `decide()` mengakses dan memutasi `_requests` / `_mandates` tanpa `self._lock`; struktur `_requests`, `_mandates`, dan `_steer_history` tumbuh tanpa batas (*unbounded memory leak* pada operasi 24/7); dan singleton `_global_approval_hub` adalah kode mati.
  3. **`crypto_audit_ledger.py` (249 LOC)**: Menulis langsung ke file JSONL di disk (melanggar Domain Purity), juga memakai *unkeyed SHA-256*, dan memiliki **0 caller produksi** meskipun diiklankan di `PRD.md` FR-4.4!
- **Dampak bagi Pemilik (Bahasa Awam) & Dampak Teknis/Finansial**:
  - **Bahasa Awam**: Fitur persetujuan transaksi dan "mandat terikat" memberi rasa aman palsu: mandat yang sudah dicabut bisa berubah aktif lagi tanpa terdeteksi, hilang jika bot restart, dan dapat membocorkan RAM perlahan selama beroperasi 24/7.
  - **Teknis/Finansial**: Cacat keamanan autentikasi internal, potensi *double-approval race*, dan *memory leak* jangka panjang.
- **Blueprint Perbaikan Konkret (*Actionable Remediation Plan*)**:
  1. Ganti seluruh penandatanganan di `BoundedMandate` dan `ApprovalTransport` ke `HMAC-SHA256` sejati (`hmac.new` + `hmac.compare_digest`), masukkan **seluruh field kritis termasuk `status`, `expires_at`, dan `nonce`** ke kanonikalisasi JSON, dan naikkan token approval ke minimal `secrets.token_urlsafe(24)` (192-bit).
  2. Tambahkan guard `math.isfinite` pada `risk_pct`/`leverage` di `allows_trade()`, tegakkan `max_daily_drawdown_pct`, baca mode paper dari `settings` (bukan env var), dan lindungi semua mutasi `ApprovalHub` dengan `self._lock` + batas kapasitas `deque(maxlen=...)`/TTL eviction.
  3. Pindahkan file I/O secret key dan persistensi ledger/mandat keluar dari `domain/risk/` ke `infrastructure/storage/`, lalu sambungkan `CryptoAuditLedger` (via port) ke jalur eksekusi atau hapus klaim palsu dari `PRD.md`.

---

#### `[F2-HIGH-02]` `_check_total_portfolio_heat`, `_check_no_duplicate` (`pair_group_id`), `_check_strategy_factor_exposure` & `_check_copula_tail_risk` Rusak/Undercount di Paper Mode
- **Tingkat Keparahan & Dimensi**: `HIGH | Dimensi A7 & A10`
- **Lokasi Eksak**:
  - [portfolio_checks.py](file:///D:/monika/src/monika/domain/risk/evaluators/portfolio_checks.py#L54-L145) (`_check_strategy_factor_exposure`)
  - [portfolio_checks.py](file:///D:/monika/src/monika/domain/risk/evaluators/portfolio_checks.py#L657-L880) (`_check_total_portfolio_heat`, `_check_copula_tail_risk`)
  - [execution_checks.py](file:///D:/monika/src/monika/domain/risk/evaluators/execution_checks.py#L600-L665) (`_check_no_duplicate`)
  - [trading.py](file:///D:/monika/src/monika/infrastructure/database/domain_models/trading.py#L500-L512) (`PaperTradeRecord.volume` fallback `0.01`)
- **Bukti Kode & Akar Masalah (*Root Cause*)**:
  1. **`_check_total_portfolio_heat` (`portfolio_checks.py:657-784`)**:
     - Membandingkan `pos_dir == "buy"` secara *case-sensitive* (`"BUY"` salah hitung arah SL).
     - Membaca `PaperTradeRecord.volume`, yang pada `trading.py:506` mengembalikan **`0.01` lot** apabila `requested_lot` bernilai `NULL` — posisi paper `0.20` lot dihitung 20x lebih kecil!
     - Mengabaikan pending `Order` yang sudah dikirim tetapi belum terisi, dan jika `proposed_heat_usd` bernilai `NaN`, perbandingan batas panas menjadi `False` (fail-open).
  2. **`_check_no_duplicate` (`execution_checks.py:607, 611, 631-659`)**: Ketika `pair_group_id` diisi (transaksi pasangan), fungsi **melewati seluruh pengecekan tabel `Order` dan `PaperTradeRecord`**, memungkinkan pembukaan duplikat tak terbatas pada mode paper!
  3. **`_check_strategy_factor_exposure` (`portfolio_checks.py:54-145`)**: Hanya melakukan kueri tabel `Position` (0% aktif pada mode paper yang menggunakan `PaperTradeRecord`), dan mengabaikan konfigurasi skalar user `max_positions_per_factor_family` untuk ke-4 keluarga faktor bawaan.
  4. **`_check_copula_tail_risk` (`portfolio_checks.py:786-880`)**: Hanya memeriksa tabel `Position` dan memotong evaluasi hanya pada `active_symbols[:3]` (posisi ke-4 dst. buta!), tidak memiliki guard pembagian-nol, dan fail-open pada fitter kosong / `<30` bar / `NaN`.
- **Dampak bagi Pemilik (Bahasa Awam) & Dampak Teknis/Finansial**:
  - **Bahasa Awam**: Pengujian di akun simulasi (paper trading) memberikan ilusi performa dan risiko yang jauh lebih aman dari kenyataan karena 4 batas keamanan portofolio tidak berfungsi dengan benar di mode paper — sehingga saat pindah ke akun live, perilaku sistem berubah drastis.
  - **Teknis/Finansial**: Mematahkan paritas *Paper-to-Live* (`AGENTS.md §5.7`) dan memungkinkan over-leverage pada mode paper maupun live dengan `pair_group_id` atau `>3` simbol aktif.
- **Blueprint Perbaikan Konkret (*Actionable Remediation Plan*)**:
  1. Normalisasi `pos_dir.lower()` dan tambahkan guard `math.isfinite(proposed_heat_usd)` di `_check_total_portfolio_heat`; sertakan eksposur pending `Order` aktif; dan larang fallback `0.01` di `PaperTradeRecord.volume` (wajibkan `requested_lot > 0` atau fail-closed).
  2. Di `_check_no_duplicate`, tetap cek duplikat simbol/grup pada `Order` dan `PaperTradeRecord` bahkan ketika `pair_group_id` ada.
  3. Satukan sumber posisi aktif (live `Position` maupun paper `PaperTradeRecord`) melalui satu metode `RiskDataProviderProtocol.get_active_exposures(is_paper)` sehingga `_check_strategy_factor_exposure` dan `_check_copula_tail_risk` bekerja identik di paper & live, tanpa pemotongan `[:3]`, dan menghormati `max_positions_per_factor_family`.

---

#### `[F2-HIGH-03]` Race Condition Double-SL Modify & Standalone Fail-Open di `ClientOrderEmulator` + Absennya `asyncio.timeout` pada 12+ Panggilan Broker Async di Domain
- **Tingkat Keparahan & Dimensi**: `HIGH | Dimensi A8`
- **Lokasi Eksak**:
  - [order_emulator.py](file:///D:/monika/src/monika/domain/execution/order_emulator.py#L404-L575), [order_emulator.py](file:///D:/monika/src/monika/domain/execution/order_emulator.py#L610-L625)
  - [position_sizing.py](file:///D:/monika/src/monika/domain/risk/position_sizing.py#L345-L390), [risk_gate.py](file:///D:/monika/src/monika/domain/risk/risk_gate.py#L510-L565), [execution_checks.py](file:///D:/monika/src/monika/domain/risk/evaluators/execution_checks.py#L415-L450), [portfolio_checks.py](file:///D:/monika/src/monika/domain/risk/evaluators/portfolio_checks.py#L225-L270), [pending_action.py](file:///D:/monika/src/monika/domain/risk/pending_action.py#L260-L300)
- **Bukti Kode & Akar Masalah (*Root Cause*)**:
  1. **Race Condition Double-SL Modify (`order_emulator.py:404-572`)**: Flag `entry.is_modifying` dicek dan di-set **di luar `self._lock`** sebelum memanggil `await self._modify_broker_sl(...)`. Dua tick harga beruntun dapat masuk bersamaan sebelum flag ditulis, menembakkan modifikasi SL ganda ke MT5.
  2. **Standalone Fail-Open & NaN Price (`order_emulator.py:614-617`)**: Ketika `broker_adapter` tidak tersedia (*standalone*), metode eksekusi mengembalikan `True` secara diam-diam seolah-olah order/SL berhasil dimodifikasi! Selain itu, `bid`/`ask` tidak diperiksa `math.isfinite`, sehingga tick `NaN` dapat memicu atau melewatkan trailing/breakeven secara tidak deterministik.
  3. **Absennya `asyncio.timeout(...)` pada 12+ Await Broker/Network di Domain**: Seluruh panggilan `await mt5_client.get_account_info()`, `get_symbol_info()`, `get_positions()`, `modify_position()`, dan `close_position()` di `order_emulator.py`, `position_sizing.py`, `risk_gate.py`, `execution_checks.py`, `portfolio_checks.py`, dan `pending_action.py` tidak dibungkus `async with asyncio.timeout(...)` — melanggar langsung `AGENTS.md §5.4`. Jika socket MT5/bridge hang, seluruh pipeline analisis/eksekusi ikut membeku permanen!
- **Dampak bagi Pemilik (Bahasa Awam) & Dampak Teknis/Finansial**:
  - **Bahasa Awam**: Saat pasar bergerak cepat, emulator dapat mengirim perintah ubah Stop Loss dua kali bersamaan ke broker; dan jika jembatan MT5 tiba-tiba membeku, seluruh sistem trading ikut macet tanpa batas waktu.
  - **Teknis/Finansial**: Pelanggaran `AGENTS.md §5.4` (deadlock/hang async) dan potensi error broker / *requote storm* akibat double-modify.
- **Blueprint Perbaikan Konkret (*Actionable Remediation Plan*)**:
  1. Pindahkan pemeriksaan dan pengaturan `entry.is_modifying = True` sepenuhnya ke dalam `async with self._lock:`, dengan `try ... finally: entry.is_modifying = False`.
  2. Ubah mode tanpa `broker_adapter` di `order_emulator.py:614-617` agar mengembalikan `False` (fail-closed) kecuali mode simulasi eksplisit dengan `SimulatedBrokerAdapter` aktif; tambahkan `if not (math.isfinite(bid) and math.isfinite(ask)): return` di awal handler tick.
  3. Bungkus setiap pemanggilan broker async (atau pindahkan sepenuhnya ke adapter infrastruktur dengan timeout terpusat) dalam `async with asyncio.timeout(5.0):` dan tangani `TimeoutError` secara fail-closed.

---

#### `[F2-HIGH-04]` Duplikasi 600-LOC & Divergensi `PositionSizer.calculate()` vs `calculate_with_session()` + `volatility_parity` Menimpa `max_lot_per_symbol` + Look-Ahead Bias
- **Tingkat Keparahan & Dimensi**: `HIGH | Dimensi A2, A5 & A7`
- **Lokasi Eksak**:
  - [position_sizing.py](file:///D:/monika/src/monika/domain/risk/position_sizing.py#L315-L915) (`calculate_with_session`) vs [position_sizing.py](file:///D:/monika/src/monika/domain/risk/position_sizing.py#L917-L1310) (`calculate`)
  - [position_sizing.py](file:///D:/monika/src/monika/domain/risk/position_sizing.py#L742-L762) (`volatility_parity` menimpa batas atas lot)
  - [position_sizing.py](file:///D:/monika/src/monika/domain/risk/position_sizing.py#L511-L525), [position_sizing.py](file:///D:/monika/src/monika/domain/risk/position_sizing.py#L1318-L1328) (Look-ahead bias tanpa `as_of`)
  - [usd_strength_proxy.py](file:///D:/monika/src/monika/domain/market/usd_strength_proxy.py#L55-L95) (Look-ahead bias tanpa `as_of`)
- **Bukti Kode & Akar Masalah (*Root Cause*)**:
  1. **Duplikasi 600+ Baris yang Sudah Berdivergensi**: `calculate_with_session()` dan `calculate()` mengkopi logika sizing yang hampir sama dalam dua fungsi raksasa (masing-masing ~400–600 LOC) namun dengan perilaku berbeda pada penanganan cent, EVT tail scaling, dan validasi — sehingga perbaikan bug pada satu fungsi hampir pasti tertinggal di fungsi pasangannya.
  2. **`volatility_parity` Menimpa Pembatasan Risiko (`L742-762`)**: Scaling `volatility_parity` dieksekusi **setelah** pemeriksaan `max_lot_per_symbol` dan `max_risk_cap`, dan langsung menimpa `recommended_lots` tanpa me-re-clamp terhadap batas maksimum lot dan risiko!
  3. **Look-Ahead Bias pada Backtest (`AGENTS.md §5.5`)**: Kueri bar EVT (`position_sizing.py:511`), konversi pip value USD-base (`position_sizing.py:1321`), dan penghitungan indeks kekuatan USD (`usd_strength_proxy.py:55-95`) mengambil harga terbaru dari `PriceOHLCV` **tanpa filter `timestamp <= as_of`** — membocorkan harga masa depan ke dalam keputusan historis backtest!
- **Dampak bagi Pemilik (Bahasa Awam) & Dampak Teknis/Finansial**:
  - **Bahasa Awam**: Pengatur ukuran posisi punya dua versi rumus berbeda yang saling tidak sinkron, fitur penyeimbang volatilitas dapat menaikkan ukuran lot melampaui batas maksimal yang Anda tetapkan, dan hasil uji backtest menjadi "curang" karena mengintip harga masa depan.
  - **Teknis/Finansial**: Pelanggaran batas lot per simbol serta rusaknya validitas ilmiah seluruh backtest (`AGENTS.md §5.5`).
- **Blueprint Perbaikan Konkret (*Actionable Remediation Plan*)**:
  1. Ekstrak seluruh perhitungan murni ke satu fungsi deterministik `PositionSizer.calculate(inputs: SizingInputs)` dan jadikan `calculate_with_session()` sekadar wrapper tipis (~40 LOC) yang mengumpulkan `SizingInputs` via `RiskDataProviderProtocol` lalu mendelegasikan 100% ke `calculate()`.
  2. Terapkan `volatility_parity` **sebelum** tahap akhir clamping (`min(lots, max_lot_per_symbol, max_risk_lots)` + `ROUND_DOWN` ke `volume_step`), sehingga tidak ada faktor scaling yang pernah melampaui batas risiko.
  3. Wajibkan parameter `as_of: datetime` (dari `clock.now()`) pada seluruh kueri historis `PriceOHLCV` di `position_sizing.py` dan `usd_strength_proxy.py` (`WHERE timestamp <= :as_of`).

---

#### `[F2-HIGH-05]` `RiskGate.resume_trading()` Tidak Menghapus `data/kill_switch.flag` + Mutasi/Commit DB di Dalam Read-Session
- **Tingkat Keparahan & Dimensi**: `HIGH | Dimensi A7, A10 & A11`
- **Lokasi Eksak**:
  - [risk_gate.py](file:///D:/monika/src/monika/domain/risk/risk_gate.py#L518-L526) (Membaca `data/kill_switch.flag`)
  - [risk_gate.py](file:///D:/monika/src/monika/domain/risk/risk_gate.py#L1334-L1371) (`resume_trading()` lupa hapus flag file)
  - [risk_gate.py](file:///D:/monika/src/monika/domain/risk/risk_gate.py#L397-L426), [risk_gate.py](file:///D:/monika/src/monika/domain/risk/risk_gate.py#L1215-L1230) (Write/flush di dalam `get_read_session()`)
  - [execution_checks.py](file:///D:/monika/src/monika/domain/risk/evaluators/execution_checks.py#L210-L246) (`session.commit()` di dalam `_check_not_paused`)
- **Bukti Kode & Akar Masalah (*Root Cause*)**:
  1. `RiskGate` mengecek keberadaan file `data/kill_switch.flag` pada `L521` untuk menolak seluruh order. Namun `resume_trading()` (`L1334-1371`) hanya me-reset kolom `is_paused` di database lalu mencatat log *"KillSwitch cleared"* — **tanpa menghapus `data/kill_switch.flag`**!
  2. Pada `risk_gate.py:398, 425`, ketika `session is None` atau terjadi *concurrent call*, `RiskGate` membuka `db_mod.get_read_session()`, namun selanjutnya memanggil `_log_verdict()` (`session.add()` + `session.flush()`, `L1222-1223`) dan `_check_not_paused()` (`await session.commit()`, `execution_checks.py:214, 243`). Melakukan write & commit di dalam read-session mematahkan batas transaksi `UnitOfWorkPort` dan memicu error lock di SQLite WAL.
- **Dampak bagi Pemilik (Bahasa Awam) & Dampak Teknis/Finansial**:
  - **Bahasa Awam**: Setelah tombol darurat (kill-switch) diaktifkan lalu Anda memilih `/resume` untuk lanjut trading, bot mengaku *"KillSwitch cleared"* tetapi tetap membeku menolak semua transaksi tanpa memberi tahu bahwa file bendera di disk masih ada.
  - **Teknis/Finansial**: Deadlock operasional bagi pemilik non-teknis dan risiko `sqlite3.OperationalError: database is locked` saat beban concurrent.
- **Blueprint Perbaikan Konkret (*Actionable Remediation Plan*)**:
  1. Kelola status kill-switch melalui `KillSwitchStorePort` tunggal yang menyinkronkan flag file (`RuntimePaths.kill_switch_flag`) dan state DB secara atomik; saat `resume_trading()` dijalankan atas otorisasi eksplisit pemilik, hapus file flag dan verifikasi ketiadaannya sebelum log sukses.
  2. Pisahkan evaluasi read-only (`evaluate`) dari audit persistence: kembalikan objek `RiskVerdict` murni, lalu serahkan pencatatan `RiskAuditLog` dan auto-unpause pada `UnitOfWorkPort` (write session eksplisit) di lapisan `application`.

---

#### `[F2-HIGH-06]` Metrik Drawdown Palsu (`get_current_risk_state` Kembalikan USD sebagai `%`) & `get_current_scorecard` Selalu Merah Palsu
- **Tingkat Keparahan & Dimensi**: `HIGH | Dimensi A11`
- **Lokasi Eksak**:
  - [risk_gate.py](file:///D:/monika/src/monika/domain/risk/risk_gate.py#L1250-L1260), [risk_gate.py](file:///D:/monika/src/monika/domain/risk/risk_gate.py#L1515-L1535) (`current_drawdown_pct` = USD!)
  - [risk_gate.py](file:///D:/monika/src/monika/domain/risk/risk_gate.py#L1373-L1457) (`get_current_scorecard`)
- **Bukti Kode & Akar Masalah (*Root Cause*)**:
  1. `update_risk_state()` (`L1254-1255`) menyimpan drawdown dalam **satuan USD** ke kolom `RiskState.current_drawdown`. Namun `get_current_risk_state()` (`L1524`) mengembalikan `"current_drawdown_pct": risk_row.current_drawdown` tanpa membagi dengan ekuitas! Kerugian `-$250` pada akun `$10.000` (`-2.5%`) tampil di Dashboard/Telegram/CLI sebagai **`-250%` drawdown**.
  2. `get_current_scorecard()` (`L1373-1457`) mengklaim memeriksa *"22-poin"* (kenyataannya 27), membuat `dummy_sizing` yang salah hitung (jarak `0.01` pada EURUSD = 100 pip tetapi diketik `sl_distance_pips=20.0`), dan memanggil `_check_evidence_gate(session, symbol)` tanpa argumen `analysis` sehingga **selalu gagal permanen** (`"analysis is missing"`).
- **Dampak bagi Pemilik (Bahasa Awam) & Dampak Teknis/Finansial**:
  - **Bahasa Awam**: Dashboard dapat menampilkan angka panik palsu seperti *"Drawdown -250%"* padahal akun hanya turun 2,5%, sementara papan inspeksi risiko selalu berwarna merah terus-menerus sehingga Anda kebal terhadap alarm (*alert fatigue*) saat bahaya nyata terjadi.
  - **Teknis/Finansial**: Melanggar standar kejujuran metrik (`AGENTS.md §2`) dan merusak panel Risk Monitoring di Dashboard & Telegram.
- **Blueprint Perbaikan Konkret (*Actionable Remediation Plan*)**:
  1. Di `get_current_risk_state()`, hitung `current_drawdown_pct = (risk_row.current_drawdown / peak_equity) * 100.0` (dengan guard `peak_equity > 0`) dan kembalikan baik `current_drawdown_usd` maupun `current_drawdown_pct` secara terpisah dan jujur.
  2. Perbaiki `get_current_scorecard()` agar merefleksikan status kesehatan sistem secara akurat (pisahkan *account-level checks* dari *trade-specific checks* seperti `evidence_gate` alih-alih memberi dummy payload cacat).

---

#### `[F2-HIGH-07]` `ModularRiskRegistry.apply_dynamic_sizing()` Membulatkan Volume ke Atas (`round(lots, 2)`), `inf -> max_lot_cap`, Fail-Open on Error & `IPostTradeInspectionPlugin` Mati
- **Tingkat Keparahan & Dimensi**: `HIGH | Dimensi A4 & A7`
- **Lokasi Eksak**:
  - [risk_rule_plugin.py](file:///D:/monika/src/monika/domain/risk/risk_rule_plugin.py#L75-L89) (`IPostTradeInspectionPlugin` tanpa runner)
  - [risk_rule_plugin.py](file:///D:/monika/src/monika/domain/risk/risk_rule_plugin.py#L185-L220) (`round(lots, 2)`, `inf`, fail-open)
- **Bukti Kode & Akar Masalah (*Root Cause*)**:
  1. `apply_dynamic_sizing()` (`L205-209`) membulatkan hasil sizing menggunakan `round(lots, 2)` (*round half to even* — **membulatkan ke atas** pada `0.016 -> 0.02`!), melanggar tegas `AGENTS.md §5.5`: *"Round volume **down**, never up (rounding up increases risk)."*
  2. Jika sebuah plugin mengembalikan `float("inf")`, kode melakukan clamping menjadi `max_lot_cap` (alih-alih menolak nilai korup!), dan jika plugin melempar `Exception`, kegagalan ditelan dan eksekusi berlanjut (*fail-open*).
  3. Antarmuka `IPostTradeInspectionPlugin` (`L75-89`) didefinisikan tetapi tidak memiliki *runner* di `ModularRiskRegistry` maupun caller di mana pun.
- **Dampak bagi Pemilik (Bahasa Awam) & Dampak Teknis/Finansial**:
  - **Bahasa Awam**: Ketika plugin sizing aktif nanti (setelah `[F2-CRIT-07]` diperbaiki), pembulatan lot dapat dinaikkan ke atas sehingga risiko transaksi melampaui batas yang diizinkan, dan bug angka tak-terhingga pada plugin justru memaksimalkan ukuran transaksi.
  - **Teknis/Finansial**: Pelanggaran langsung `AGENTS.md §1` & `§5.5`.
- **Blueprint Perbaikan Konkret (*Actionable Remediation Plan*)**:
  1. Ganti `round(lots, 2)` dengan `Decimal(str(lots)).quantize(Decimal(str(volume_step)), rounding=ROUND_DOWN)`.
  2. Tolak (*fail-closed*) bila plugin mengembalikan `NaN`/`Inf`/`<= 0` atau melempar exception (atau batasi plugin agar hanya boleh **menurunkan** ukuran lot `<= base_lots`, never increase).
  3. Implementasikan metode `run_post_trade_inspections()` di `ModularRiskRegistry` dan sambungkan pasca-eksekusi, atau hapus `IPostTradeInspectionPlugin` bila tidak dipakai (YAGNI).

---

#### `[F2-HIGH-08]` Fragmentasi Port & Service Locator (`domain/ports/*` vs `domain/risk/ports.py` 16 Global `Any`, 3 Antarmuka Broker, `ensure_risk_ports_registered` Silent Swallow)
- **Tingkat Keparahan & Dimensi**: `HIGH | Dimensi A1, A2, A3 & A5`
- **Lokasi Eksak**:
  - [domain/ports/](file:///D:/monika/src/monika/domain/ports/__init__.py#L1-L40) (9 file, termasuk [event_publisher.py](file:///D:/monika/src/monika/domain/ports/event_publisher.py#L1-L32) yang membocorkan `session`, [harness_ports.py](file:///D:/monika/src/monika/domain/ports/harness_ports.py#L1-L40) 0 caller, [execution.py](file:///D:/monika/src/monika/domain/ports/execution.py#L1-L132))
  - [domain/risk/ports.py](file:///D:/monika/src/monika/domain/risk/ports.py#L1-L265) (16 global `Any`, `InstrumentRegistryProtocol` & `ApprovalTransportProtocol` 0 caller, `ensure_risk_ports_registered`)
  - [broker_plugin.py](file:///D:/monika/src/monika/domain/execution/broker_plugin.py#L1-L260) (Antarmuka broker ke-2)
- **Bukti Kode & Akar Masalah (*Root Cause*)**:
  1. **Dua Direktori Port yang Tumpang Tindih**: `domain/ports/*` memakai pola Hexagonal clean (`Protocol` + injeksi konstruktor), sedangkan `domain/risk/ports.py` memakai *anti-pattern* **Global Service Locator** berisi 16 variabel global bertipe `Any` (`_risk_data_provider: Any = None`, dll.) dan fungsi `ensure_risk_ports_registered()` yang menelan error impor secara diam-diam (*silent swallow*).
  2. **Tiga Antarmuka Broker Bersaing**: `BrokerPort` (`domain/ports/execution.py`), `BrokerPlugin` (`domain/execution/broker_plugin.py`), dan `broker_client_factory` (`domain/risk/ports.py`) mendefinisikan metode dan tipe return yang tidak seragam (salah satu penyebab langsung `[F2-CRIT-04]` `PositionData` vs `dict`!).
  3. **Kebocoran Kontrak & Orphan Ports**: `domain/ports/event_publisher.py` menerima argumen `session: Any` (membocorkan SQLAlchemy ke kontrak port) dan memiliki 0 caller; `domain/ports/harness_ports.py` memiliki 0 caller; `InstrumentRegistryProtocol` & `ApprovalTransportProtocol` di `domain/risk/ports.py` memiliki 0 caller.
- **Dampak bagi Pemilik (Bahasa Awam) & Dampak Teknis/Finansial**:
  - **Bahasa Awam**: "Colokan listrik" antara otak risiko, broker, dan database dibuat dalam tiga standar berbeda yang tidak saling cocok, sehingga komponen sering gagal tersambung secara diam-diam.
  - **Teknis/Finansial**: Memicu mismatch tipe lintas layer (`PositionData` vs `dict`), menyulitkan pengujian terisolasi, dan menyebabkan *global mutable state* antar test/worker.
- **Blueprint Perbaikan Konkret (*Actionable Remediation Plan*)**:
  1. Konsolidasikan seluruh protokol domain ke dalam satu paket `src/monika/domain/ports/` (pindahkan `RiskDataProviderProtocol` ke `domain/ports/risk.py`).
  2. Hapus Service Locator global di `domain/risk/ports.py` dan gunakan Constructor Injection eksplisit melalui `ServiceContainer` di `bootstrap.py`.
  3. Satukan `BrokerPort`, `BrokerPlugin`, dan `broker_client_factory` menjadi satu `BrokerPort` kanonik dengan tipe return typed-entity (`PositionEntity`, `OrderEntity`), bukan `dict[str, Any]`.
  4. Hapus port orphan (`event_publisher.py`, `harness_ports.py`, `InstrumentRegistryProtocol`, `ApprovalTransportProtocol`) jika tidak memiliki implementasi & caller nyata.

---

#### `[F2-HIGH-09]` Suite Test Fase 2 Gagal di `main` (Non-Deterministik Jam Dinding 23 UTC), Polusi Deteksi `MagicMock` di Kode Produksi & 41 File Test Mock-Heavy
- **Tingkat Keparahan & Dimensi**: `HIGH | Dimensi A12`
- **Lokasi Eksak**:
  - [test_hybrid_phase_ab_gates.py](file:///D:/monika/tests/risk/test_hybrid_phase_ab_gates.py#L630-L655) (Gagal `KeyError: 'EURUSD'` pada 23 UTC)
  - [position.py](file:///D:/monika/src/monika/domain/entities/position.py#L80-L101) (Polusi `MagicMock`/`AsyncMock` di kode produksi!)
  - [risk_gate.py](file:///D:/monika/src/monika/domain/risk/risk_gate.py#L415-L420), [risk_gate.py](file:///D:/monika/src/monika/domain/risk/risk_gate.py#L878-L885), [risk_gate.py](file:///D:/monika/src/monika/domain/risk/risk_gate.py#L1480-L1498) (Polusi deteksi `unittest.mock` & `asyncio.iscoroutine` di kode produksi!)
  - [test_execution_fortress_hardening.py](file:///D:/monika/tests/risk/test_execution_fortress_hardening.py) (`RuntimeWarning: coroutine 'AsyncMockMixin._execute_mock_call' was never awaited` pada `position_sizing.py:477`)
  - [test_application_execution_full_coverage.py](file:///D:/monika/tests/execution/test_application_execution_full_coverage.py) (528 mocks), [test_domain_risk_full_coverage.py](file:///D:/monika/tests/risk/test_domain_risk_full_coverage.py) (120 mocks)
- **Bukti Kode & Akar Masalah (*Root Cause*)**:
  1. **Test Baseline Merah di `main`**: Eksekusi `venv\Scripts\python.exe -m pytest tests/domain tests/risk tests/execution -q -m "not live and not network"` gagal dengan `1 failed, 551 passed, 2 warnings in 98.61s`. `test_reactive_graph_and_execution_node_withhold_discount_and_forward_trailing` gagal dengan `KeyError: 'EURUSD'` karena berjalan di luar jam 6–22 UTC tanpa injeksi `clock`. Total **29 file test** memakai `datetime.now()` tanpa `clock`.
  2. **Polusi Kode Produksi demi Memuaskan Mock (`AGENTS.md §2` Pelanggaran Berat)**: Baik `PositionEntity.from_orm()` (`position.py:80-101`) maupun `RiskGate` (`risk_gate.py:415, 880, 1484-1496`) memuat cabang `if "Mock" in type(x).__name__` atau `isinstance(..., unittest.mock.Mock)` langsung di dalam kode produksi!
  3. **Test Teater Berbasis Mock (41 File >= 10 Mocks)**: `test_application_execution_full_coverage.py` menggunakan **528 mock** untuk 9 fungsi test dan `test_domain_risk_full_coverage.py` menggunakan **120 mock** — menghasilkan angka coverage tinggi semu sementara 16 bug kritis (`PROOF 1`–`PROOF 16`) lolos 100% tak terdeteksi!
- **Dampak bagi Pemilik (Bahasa Awam) & Dampak Teknis/Finansial**:
  - **Bahasa Awam**: Lebih dari 550 tes terlihat "hijau", tetapi banyak di antaranya hanya menguji boneka palsu (*mock*), bahkan kode produksi diubah khusus agar tes boneka itu lulus — itulah sebabnya 16 bug fatal di Benteng Risiko tidak pernah tertangkap oleh tes.
  - **Teknis/Finansial**: Regresi senyap (*false green CI*) dan *flaky test suite* yang gagal tergantung jam berapa CI dijalankan.
- **Blueprint Perbaikan Konkret (*Actionable Remediation Plan*)**:
  1. Hapus 100% kode deteksi `Mock` / `unittest.mock` dari `src/monika/domain/entities/position.py` dan `src/monika/domain/risk/risk_gate.py`, lalu perbaiki test yang mengirim `MagicMock` mentah agar mengirim `PositionEntity` / stub domain yang valid.
  2. Suntikkan `FixedClock(datetime(2026, 6, 10, 12, 0, tzinfo=UTC))` pada `test_hybrid_phase_ab_gates.py` dan 28 file test lain yang bergantung pada `datetime.now()`.
  3. Perbaiki `AsyncMock` yang tidak di-await di `test_execution_fortress_hardening.py` (memicu warning `position_sizing.py:477`), dan ganti test mock-heavy pada `RiskGate`/`PositionSizer` dengan tes integrasi SQLite in-memory + `hypothesis` (lihat Bagian 6.2).

---

#### `[F2-HIGH-10]` Drift Masif Konfigurasi YAML vs Kode Domain (`trading.timeframes`, `macro_gate_exempt_strategies`, `vix_thresholds`, `weekend_management.exempted_symbols`, `max_daily_trades`, `post_sl_cooldown_hours`, AST Docs Drift)
- **Tingkat Keparahan & Dimensi**: `HIGH | Dimensi A6`
- **Lokasi Eksak**:
  - [settings.example.yaml](file:///D:/monika/config/settings.example.yaml#L1-L300)
  - [risk_gate.py](file:///D:/monika/src/monika/domain/risk/risk_gate.py#L140-L220) (`max_daily_trades` vs YAML, `post_sl_cooldown_hours`)
  - [market_checks.py](file:///D:/monika/src/monika/domain/risk/evaluators/market_checks.py#L105-L145), [market_checks.py](file:///D:/monika/src/monika/domain/risk/evaluators/market_checks.py#L465-L545) (`vix_thresholds`, `macro_gate_exempt_strategies`, `weekend_management.exempted_symbols`)
  - [playbook_screener.py](file:///D:/monika/src/monika/domain/market/playbook_screener.py#L120-L165) (`trading.timeframes`)
  - `STRUCTURE.md` & `INDEX.md` (`scripts/generate_ast_docs.py --check` EXIT 1)
- **Bukti Kode & Akar Masalah (*Root Cause*)**:
  1. Sejumlah kunci konfigurasi di `config/settings.example.yaml` tidak sinkron nama/path-nya atau diabaikan sepenuhnya oleh pembacaan kode di `domain/risk/` dan `domain/market/`:
     - `macro_gate_exempt_strategies` di YAML diabaikan oleh `market_checks.py:518-535` (kode malah membaca `metadata["macro_gate_exempt"]`).
     - `vix_thresholds` & `paper_trading` di `market_checks.py:108` salah path terhadap `trading.paper_trading.enabled`.
     - `weekend_management.exempted_symbols`, `max_daily_trades`, `post_sl_cooldown_hours`, dan `trading.timeframes` memiliki perbedaan kunci/default antara skema Pydantic/YAML dan fallback hardcoded di evaluator.
  2. **AST Docs Drift Aktif di `main`**: Eksekusi `venv\Scripts\python.exe scripts/generate_ast_docs.py --check` (pada working tree bersih tanpa `scratch/`) gagal dengan exit code `1`: `[DRIFT DETECTED] D:\Monika\STRUCTURE.md` dan `D:\Monika\INDEX.md` tidak sinkron dengan AST kode saat ini.
- **Dampak bagi Pemilik (Bahasa Awam) & Dampak Teknis/Finansial**:
  - **Bahasa Awam**: Anda mengubah pengaturan risiko di file konfigurasi (`settings.yaml`), tetapi program diam-diam mengabaikan angka yang Anda tulis dan tetap memakai angka bawaan yang ditanam di dalam kode.
  - **Teknis/Finansial**: Konfigurasi risiko *silent no-op* dan kegagalan Gate 7 CI (`generate_ast_docs.py --check`).
- **Blueprint Perbaikan Konkret (*Actionable Remediation Plan*)**:
  1. Wajibkan `RiskGate`, `PositionSizer`, dan semua evaluator menerima objek `RiskSettings` / `TradingSettings` bertipe Pydantic yang tervalidasi (bukan `dict.get("...")` bebas).
  2. Audit dan selaraskan setiap key di `config/settings.example.yaml` agar terpetakan 1-ke-1 ke field Pydantic dan tambahkan test validasi `settings.example.yaml -> SettingsModel` tanpa key tak terpakai.
  3. Jalankan `venv\Scripts\python.exe scripts/generate_ast_docs.py` pada siklus perbaikan nanti untuk menyinkronkan `STRUCTURE.md` & `INDEX.md`.


---

### 4.3 Temuan `MEDIUM` (6 Temuan — Utang Arsitektur, Reliabilitas & Performa)

#### `[F2-MED-01]` 5 *God Files* (>800 LOC), *Mixin Soup* (`_RiskGateMixinBase` Kurang 10 Atribut), 108 Blok `except Exception` & 10+ Global Singletons
- **Tingkat Keparahan & Dimensi**: `MEDIUM | Dimensi A5`
- **Lokasi Eksak**:
  - [position_sizing.py](file:///D:/monika/src/monika/domain/risk/position_sizing.py#L1-L1707) (1.707 LOC)
  - [risk_gate.py](file:///D:/monika/src/monika/domain/risk/risk_gate.py#L1-L1539) (1.539 LOC)
  - [playbook_screener.py](file:///D:/monika/src/monika/domain/market/playbook_screener.py#L1-L1252) (1.252 LOC)
  - [portfolio_checks.py](file:///D:/monika/src/monika/domain/risk/evaluators/portfolio_checks.py#L1-L882) (882 LOC)
  - [approval_hub.py](file:///D:/monika/src/monika/domain/risk/approval_hub.py#L1-L872) (872 LOC)
  - [base.py](file:///D:/monika/src/monika/domain/risk/evaluators/base.py#L1-L173) (`_RiskGateMixinBase` tidak mendeklarasikan ~10 atribut yang diakses evaluator)
- **Bukti Kode & Akar Masalah (*Root Cause*)**:
  - Lima file di atas menyumbang **6.252 LOC (34,5% dari seluruh 71 file Fase 2)**.
  - `RiskGate` menggunakan multiple inheritance (*Mixin Soup*) dari 4 evaluator (`ExecutionChecksMixin`, `PortfolioChecksMixin`, `MarketChecksMixin`, `IntelligenceChecksMixin`), namun `_RiskGateMixinBase` tidak mendeklarasikan ~10 atribut instance yang diakses silang oleh mixin — memicu ketergantungan implisit dan rapuh saat refactoring.
  - Terdapat **108 blok `except Exception`** di Fase 2 (banyak di antaranya menelan error kueri DB/broker ke nilai default `None`/`[]`/`0.0`/`True`), serta **10+ global mutable singleton** (`_MODEL_REGISTRY`, `_BOUND_MODULE_GLOBALS`, `_global_approval_hub`, `_instance` pada `ModularRiskRegistry`, `_risk_data_provider` dkk. di `domain/risk/ports.py`).
- **Dampak bagi Pemilik (Bahasa Awam) & Dampak Teknis/Finansial**:
  - **Bahasa Awam**: File-file inti terlalu gemuk dan saling bertautan secara tak kasatmata; memperbaiki satu aturan berisiko merusak aturan lain secara tak terduga.
  - **Teknis/Finansial**: Beban kognitif tinggi, rentan regresi, dan polusi state antar-test.
- **Blueprint Perbaikan Konkret (*Actionable Remediation Plan*)**:
  1. Ubah pewarisan 4 Mixin pada `RiskGate` menjadi **Komposisi eksplisit** (`List[RiskRuleEvaluator]` dengan kontrak input `RiskEvaluationContext` yang imutabel).
  2. Pecah `position_sizing.py` (1.707 LOC) menjadi `sizing_engine.py` (core math Decimal), `evt_tail_sizer.py`, dan `kelly_volatility_scaler.py`; pecah `playbook_screener.py` (1.252 LOC) dengan menghapus seluruh duplikat indikator dan memisahkan katalog loader.
  3. Audit setiap blok dari 108 `except Exception`: persempit ke tipe exception spesifik dan pastikan jalur risiko selalu *fail-closed* atau me-re-raise dengan log konteks.

---

#### `[F2-MED-02]` `CandleRingBuffer` & `MarketDataBus`: `on_tick` Timpa Volume jadi `0.0`, Timestamp Rusak jadi Epoch `0`, Out-of-Order Corruption & Alokasi 48KB+Rust pada Pure Read
- **Tingkat Keparahan & Dimensi**: `MEDIUM | Dimensi A7 & A8`
- **Lokasi Eksak**:
  - [candle_ring_buffer.py](file:///D:/monika/src/monika/domain/market/candle_ring_buffer.py#L85-L260)
  - [market_data_bus.py](file:///D:/monika/src/monika/domain/market/market_data_bus.py#L1-L260)
- **Bukti Kode & Akar Masalah (*Root Cause*)**:
  1. `CandleRingBuffer.on_tick()` menimpa kolom `volume` candle aktif menjadi `0.0` ketika tick baru datang tanpa volume dan tidak memvalidasi `math.isfinite(price)` — satu tick `NaN` merusak indikator bar berjalan.
  2. Timestamp yang gagal diparse di-coerce ke epoch `0` (`1970-01-01`), dan candle yang datang tidak berurutan (*out-of-order*) tetap disisipkan tanpa pengecekan monotonisitas sehingga merusak urutan *ring buffer*.
  3. Di `MarketDataBus.has_sufficient_bars()` (operasi baca murni), fungsi mengalokasikan buffer array penuh (~48KB+ plus panggilan bridge Rust) hanya untuk mengecek panjang bar — memicu tekanan GC / kebocoran performa pada loop tick frekuensi tinggi.
- **Dampak bagi Pemilik (Bahasa Awam) & Dampak Teknis/Finansial**:
  - **Bahasa Awam**: Data harga live bisa kehilangan informasi volume, tercemar oleh 1 tick harga rusak, dan memakan memori/CPU berlebihan saat memantau banyak pair 24/7.
  - **Teknis/Finansial**: Indikator berbasis volume (`VWAP`, `OBV`, `ADV`) salah hitung pada candle berjalan; alokasi memori berlebihan pada hot path.
- **Blueprint Perbaikan Konkret (*Actionable Remediation Plan*)**:
  1. Di `CandleRingBuffer.on_tick()`: tolak tick jika `not math.isfinite(price)` atau `price <= 0`; akumulasikan `volume += tick_volume` (jangan reset ke `0.0`); tolak timestamp tak valid atau lebih lama dari bar terakhir (`ts < last_ts`).
  2. Di `MarketDataBus.has_sufficient_bars()`: kembalikan `self._buffers[key].count >= min_bars` dalam O(1) tanpa alokasi salinan array maupun panggilan Rust.

---

#### `[F2-MED-03]` Duplikasi 4 Modul Korelasi, 4+ Regime Classifier, `Order.transition_to` (3 Tempat), `get_trading_day_start` (2 Tempat) & Re-implementasi Indikator di `PlaybookScreener`
- **Tingkat Keparahan & Dimensi**: `MEDIUM | Dimensi A2`
- **Lokasi Eksak**:
  - Korelasi (4 modul): [dynamic_correlation.py](file:///D:/monika/src/monika/domain/market/dynamic_correlation.py), [correlation_matrix.py](file:///D:/monika/src/monika/domain/risk/correlation_matrix.py), [portfolio_correlation_gate.py](file:///D:/monika/src/monika/domain/risk/portfolio_correlation_gate.py), [rolling_correlation_calculator.py](file:///D:/monika/src/monika/application/analysis/calculators/rolling_correlation_calculator.py)
  - Regime (4+ modul): [domain/macro/regime_classifier.py](file:///D:/monika/src/monika/domain/macro/regime_classifier.py), [application/analysis/calculators/regime_classifier.py](file:///D:/monika/src/monika/application/analysis/calculators/regime_classifier.py) (shim ke `technical_regime_calculator.py`), `hmm_regime.py`, `domain/indicators/regime_detector.py`
  - Approval Transport (2 modul): [domain/risk/approval_transport.py](file:///D:/monika/src/monika/domain/risk/approval_transport.py) vs [infrastructure/brokers/approval_transport.py](file:///D:/monika/src/monika/infrastructure/brokers/approval_transport.py)
  - `Order.transition_to` (3 tempat): [order.py](file:///D:/monika/src/monika/domain/entities/order.py), [order_status.py](file:///D:/monika/src/monika/domain/entities/order_status.py), [state_machine.py](file:///D:/monika/src/monika/domain/execution/state_machine.py)
  - `get_trading_day_start` (2 tempat): [risk_gate.py](file:///D:/monika/src/monika/domain/risk/risk_gate.py#L95-L120) vs [evaluators/base.py](file:///D:/monika/src/monika/domain/risk/evaluators/base.py#L30-L55)
  - Indikator duplikat: [playbook_screener.py](file:///D:/monika/src/monika/domain/market/playbook_screener.py#L240-L430) (EMA, RSI, ATR, Stoch, BB, dan "Supertrend palsu" yang sebenarnya hanya `EMA50`!)
- **Bukti Kode & Akar Masalah (*Root Cause*)**:
  - Modul dengan tanggung jawab identik ditulis berulang kali di berbagai folder tanpa konsolidasi (detail lengkap ada pada Tabel 5.2). Khusus di `playbook_screener.py`, fungsi indikator teknikal ditulis ulang secara manual (termasuk "Supertrend" yang ternyata hanya membandingkan harga terhadap `EMA50`), bukannya memanggil kernel kanonik di `domain/indicators/` atau Rust `monika_core_rs`.
  - Di `state_machine.py` (0 direct prod callers), fallback transisi membuang metadata fill (`filled_price`, `filled_volume`).
- **Dampak bagi Pemilik (Bahasa Awam) & Dampak Teknis/Finansial**:
  - **Bahasa Awam**: Rumus indikator, korelasi, dan pembacaan kondisi pasar dihitung dengan cara yang berbeda-beda di berbagai bagian sistem — sinyal yang dilihat screener bisa berbeda dari yang dilihat strategi maupun benteng risiko.
  - **Teknis/Finansial**: Inkonsistensi hasil kuantitatif dan biaya perawatan berlipat ganda.
- **Blueprint Perbaikan Konkret (*Actionable Remediation Plan*)**:
  - Eksekusi matriks konsolidasi di **Bagian 5.2**: pilih satu sumber kebenaran per konsep (mis. delegasikan semua indikator `PlaybookScreener` ke `domain/indicators/`, hapus duplikat `get_trading_day_start`, satukan state machine order ke `domain/entities/order.py`, dan gabungkan kontrak `approval_transport`).

---

#### `[F2-MED-04]` Bug Waktu & DST: `assess_weekend_gap_risk` Hardcode 21 UTC & `.rstrip("m")` Dead Code; `session_info.py` Tidak Konversi UTC; `swap_estimator.py` Naive Rollover
- **Tingkat Keparahan & Dimensi**: `MEDIUM | Dimensi A6 & A7`
- **Lokasi Eksak**:
  - [market_checks.py](file:///D:/monika/src/monika/domain/risk/evaluators/market_checks.py#L250-L330) (`assess_weekend_gap_risk`)
  - [session_info.py](file:///D:/monika/src/monika/domain/market/session_info.py#L40-L150)
  - [swap_estimator.py](file:///D:/monika/src/monika/domain/market/swap_estimator.py#L30-L95)
- **Bukti Kode & Akar Masalah (*Root Cause*)**:
  1. `assess_weekend_gap_risk` meng-hardcode penutupan pasar Jumat pukul **21:00 UTC** sepanjang tahun tanpa memperhitungkan DST New York (NY 17:00 EDT = **21:00 UTC** di musim panas, tetapi **22:00 UTC** di musim dingin EST!), melanggar `AGENTS.md §5.5`. Selain itu, kode melakukan `symbol.upper().rstrip("m")` — karena sudah di-`.upper()`, huruf kecil `"m"` tidak pernah ada (*dead code* untuk suffix broker seperti `EURUSDm` -> `EURUSDM`!).
  2. `session_info.py` menerima `current_time_utc` tanpa memaksa `.astimezone(UTC)` pada datetime non-UTC ber-offset, dan skema output sesinya berbeda dari ekspektasi caller tertentu.
  3. `swap_estimator.py` mengembalikan `0.0` saat `holding_hours < 24` meskipun posisi melewati jam rollover 17:00 NY (21:00/22:00 UTC) dan memakai aritmetika rollover naive tanpa kalender NY + aturan *triple swap* Rabu yang sadar timezone.
- **Dampak bagi Pemilik (Bahasa Awam) & Dampak Teknis/Finansial**:
  - **Bahasa Awam**: Pengaman jelang penutupan pasar akhir pekan meleset 1 jam selama setengah tahun (musim dingin AS), simbol berakhiran huruf broker seperti `BTCUSDm` gagal dikenali sebagai pengecualian 24/7, dan biaya inap (swap) posisi jangka pendek yang melewati tengah malam dihitung nol.
  - **Teknis/Finansial**: Risiko *weekend gap* tak terproteksi selama musim dingin EST dan kesalahan estimasi biaya *carry/swap*.
- **Blueprint Perbaikan Konkret (*Actionable Remediation Plan*)**:
  1. Gunakan `zoneinfo.ZoneInfo("America/New_York")` (`17:00` NY close) untuk penutupan Jumat dan titik rollover harian di `assess_weekend_gap_risk`, `session_info.py`, dan `swap_estimator.py`.
  2. Ganti `symbol.upper().rstrip("m")` dengan `canonical_symbol(symbol)` dari `instrument_identity.py`.
  3. Di `swap_estimator.py`, hitung jumlah batas rollover 17:00 NY yang dilewati antara `open_time_utc` dan `open_time_utc + timedelta(hours=holding_hours)`, termasuk penggandaan 3x pada rollover Rabu.

---

#### `[F2-MED-05]` N+1 Database Queries pada 4 Evaluator `RiskGate`
- **Tingkat Keparahan & Dimensi**: `MEDIUM | Dimensi A10`
- **Lokasi Eksak**:
  - [portfolio_checks.py](file:///D:/monika/src/monika/domain/risk/evaluators/portfolio_checks.py#L105-L120) (`_check_strategy_factor_exposure`: `session.get` dalam loop)
  - [portfolio_checks.py](file:///D:/monika/src/monika/domain/risk/evaluators/portfolio_checks.py#L298-L320) (`_check_daily_drawdown`: hingga 4 query `PriceOHLCV` + 1 `AssetAnalysis` per open paper trade!)
  - [portfolio_checks.py](file:///D:/monika/src/monika/domain/risk/evaluators/portfolio_checks.py#L740-L755) (`_check_total_portfolio_heat`: kueri dalam loop)
  - [portfolio_checks.py](file:///D:/monika/src/monika/domain/risk/evaluators/portfolio_checks.py#L838-L855) (`_check_copula_tail_risk`: kueri OHLCV berulang per simbol)
- **Bukti Kode & Akar Masalah (*Root Cause*)**:
  - Setiap evaluasi `RiskGate` dapat menembakkan **20 hingga 60+ kueri SQL individual** dalam loop sekuensial ke SQLite hanya untuk menghitung eksposur portofolio yang sudah ada.
- **Dampak bagi Pemilik (Bahasa Awam) & Dampak Teknis/Finansial**:
  - **Bahasa Awam**: Semakin banyak posisi yang dibuka, semakin lambat Benteng Risiko mengambil keputusan, meningkatkan risiko selisih harga (*slippage*) dan *database lock*.
  - **Teknis/Finansial**: Melanggar anggaran latensi `PRD.md` untuk Plane 2 dan memperparah contention pada SQLite WAL.
- **Blueprint Perbaikan Konkret (*Actionable Remediation Plan*)**:
  - Setelah migrasi ke `RiskDataProviderProtocol` (`[F2-CRIT-01]`), sediakan metode batch (`get_latest_closes(symbols, as_of)`, `get_analyses_by_ids(ids)`, `get_ohlcv_batch(symbols, limit, as_of)`) menggunakan klausa SQL `IN (...)` dalam 1 kueri tunggal.

---

#### `[F2-MED-06]` `SizingCalculator` Salah Nama & Tidak Cek `NaN` + `PositionEntity`/`OrderEntity` Tanpa Validasi `>0`/Finite & Default `is_paper=False`
- **Tingkat Keparahan & Dimensi**: `MEDIUM | Dimensi A2 & A7`
- **Lokasi Eksak**:
  - [sizing_calculator.py](file:///D:/monika/src/monika/domain/execution/sizing_calculator.py#L1-L168)
  - [position.py](file:///D:/monika/src/monika/domain/entities/position.py#L15-L78)
  - [order.py](file:///D:/monika/src/monika/domain/entities/order.py#L20-L95)
- **Bukti Kode & Akar Masalah (*Root Cause*)**:
  1. `domain/execution/sizing_calculator.py` bernama `SizingCalculator` (membingungkan terhadap `domain/risk/position_sizing.py`), padahal fungsi utamanya hanyalah *lot normalizer / tranche splitter*, tidak memiliki guard `math.isfinite` terhadap `NaN`/`Inf` pada `lot_size` atau `step`, dan mengandalkan `float` alih-alih `Decimal`.
  2. `PositionEntity` (`position.py`) dan `OrderEntity` (`order.py`) tidak memvalidasi invariansi domain dasar pada `__post_init__` (`volume > 0`, harga finite `> 0`, arah ter-normalisasi), serta **`is_paper` memiliki nilai default `False`** — bertentangan dengan prinsip `AGENTS.md §1` (*Paper trading by default: `paper_trading.enabled` defaults to `true`*)!
- **Dampak bagi Pemilik (Bahasa Awam) & Dampak Teknis/Finansial**:
  - **Bahasa Awam**: Objek dasar order dan posisi secara bawaan menganggap dirinya transaksi **uang asli (live)** bila pemanggil lupa mengisi parameter `is_paper=True`, dan menerima nilai harga/lot yang rusak tanpa protes.
  - **Teknis/Finansial**: Risiko kesalahan routing mode paper -> live pada konstruktor entity baru.
- **Blueprint Perbaikan Konkret (*Actionable Remediation Plan*)**:
  1. Ganti default `is_paper: bool = True` pada `OrderEntity` dan `PositionEntity` (atau jadikan wajib eksplisit tanpa default), dan tambahkan validasi `__post_init__` untuk `math.isfinite` & `volume > 0`.
  2. Ubah nama `SizingCalculator` menjadi `LotTrancheNormalizer` (atau gabungkan ke `domain/risk/position_math.py`), gunakan `Decimal` + `ROUND_DOWN`, dan tolak `NaN`/`Inf`/`<= 0`.

---

### 4.4 Temuan `LOW` (4 Temuan — Kebersihan Kode, Kata Kunci & Cakupan Test)

#### `[F2-LOW-01]` `"naval blockade"` Salah Masuk `DEESCALATION_KEYWORDS` & Keyword 2-Huruf `"qt"` di `news_impact_keywords.py`
- **Tingkat Keparahan & Dimensi**: `LOW | Dimensi A7`
- **Lokasi Eksak**: [news_impact_keywords.py](file:///D:/monika/src/monika/domain/market/news_impact_keywords.py#L20-L95)
- **Bukti Kode & Akar Masalah (*Root Cause*)**:
  - Frasa militer ekskalatif `"naval blockade"` salah ditempatkan di dalam `DEESCALATION_KEYWORDS` (seharusnya `ESCALATION_KEYWORDS`), sehingga berita blokade laut geopolitik dibaca sebagai sinyal meredanya konflik!
  - Keyword 2-huruf `"qt"` (Quantitative Tightening) rawan *false positive* jika dicocokkan sebagai substring biasa (tanpa word boundary `\bqt\b`).
- **Dampak bagi Pemilik & Teknis**: Salah baca sentimen berita geopolitik pada aset safe-haven (XAUUSD, Oil, USD).
- **Blueprint Perbaikan Konkret**: Pindahkan `"naval blockade"` ke `ESCALATION_KEYWORDS`, dan pastikan pencocokan akronim pendek (`"qt"`, `"qe"`) memakai regex word-boundary `\b...\b` case-insensitive.

---

#### `[F2-LOW-02]` `OrderStatus` `VALID_ORDER_TRANSITIONS` Duplikat `ABORT_REQUESTED` 5x & `currency_utils` Kembalikan `("USD", "USD")` Duplikat
- **Tingkat Keparahan & Dimensi**: `LOW | Dimensi A5`
- **Lokasi Eksak**:
  - [order_status.py](file:///D:/monika/src/monika/domain/entities/order_status.py#L45-L90)
  - [currency_utils.py](file:///D:/monika/src/monika/domain/market/currency_utils.py#L25-L65)
- **Bukti Kode & Akar Masalah (*Root Cause*)**:
  - `VALID_ORDER_TRANSITIONS` mengulang anggota `OrderStatus.ABORT_REQUESTED` hingga 5 kali secara redundan dalam definisi set/transisi; dan `currency_utils` untuk instrumen tertentu (mis. `US500`/`DXY`) mengembalikan pasangan mata uang duplikat `("USD", "USD")` alih-alih `("USD",)` atau pasangan base/quote yang jelas.
- **Dampak bagi Pemilik & Teknis**: Kebingungan pemeliharaan dan potensi penghitungan eksposur USD ganda (2x) oleh konsumen `currency_utils`.
- **Blueprint Perbaikan Konkret**: Bersihkan duplikasi entri di `VALID_ORDER_TRANSITIONS` dan dedup/perbaiki pemetaan indeks USD di `currency_utils.py`.

---

#### `[F2-LOW-03]` Logger Non-Standar (`"TradingAgent.*"`), Inkonsistensi CRLF/LF & Unused Imports
- **Tingkat Keparahan & Dimensi**: `LOW | Dimensi A5`
- **Lokasi Eksak**:
  - [risk_gate.py](file:///D:/monika/src/monika/domain/risk/risk_gate.py#L28-L35), [position_sizing.py](file:///D:/monika/src/monika/domain/risk/position_sizing.py#L26-L32), [approval_hub.py](file:///D:/monika/src/monika/domain/risk/approval_hub.py#L20-L28) (`logging.getLogger("TradingAgent....")`)
  - [execution_checks.py](file:///D:/monika/src/monika/domain/risk/evaluators/execution_checks.py#L1-L20) (unused `importlib`), [dynamic_correlation.py](file:///D:/monika/src/monika/domain/market/dynamic_correlation.py#L1-L20) (unused `numpy`), [execution/base.py](file:///D:/monika/src/monika/domain/execution/base.py#L1-L25) (unused `Any`)
- **Bukti Kode & Akar Masalah (*Root Cause*)**:
  - Sebagian modul masih memakai nama logger legacy `"TradingAgent.*"` alih-alih `logging.getLogger(__name__)` sebagaimana diwajibkan `AGENTS.md §5.3`, sehingga filter log berbasis hierarki `monika.domain.*` melewatkannya.
- **Dampak bagi Pemilik & Teknis**: Fragmentasi log observability dan noise minor pada kode.
- **Blueprint Perbaikan Konkret**: Standarkan seluruh logger ke `logging.getLogger(__name__)`, hapus import tak terpakai, dan normalkan line endings via `.gitattributes` / `ruff`.

---

#### `[F2-LOW-04]` 3 Modul Tanpa Test Coverage (`snapshots.py`, `trade_trigger.py`, `usd_strength_proxy.py`) & `HarnessDiff` Mutable Default `dict`
- **Tingkat Keparahan & Dimensi**: `LOW | Dimensi A5 & A12`
- **Lokasi Eksak**:
  - [snapshots.py](file:///D:/monika/src/monika/domain/entities/snapshots.py#L1-L146) (0 prod, 0 test)
  - [trade_trigger.py](file:///D:/monika/src/monika/domain/entities/trade_trigger.py#L1-L65) (0 test)
  - [usd_strength_proxy.py](file:///D:/monika/src/monika/domain/market/usd_strength_proxy.py#L1-L128) (0 test)
  - [harness/models.py](file:///D:/monika/src/monika/domain/harness/models.py#L45-L75) (`HarnessDiff` mutable default)
- **Bukti Kode & Akar Masalah (*Root Cause*)**:
  - Tiga file domain tidak memiliki cakupan test sama sekali, dan `HarnessDiff` di `domain/harness/models.py` menggunakan pola default dict mutable yang rawan berbagi state antar instance bila tidak memakai `Field(default_factory=dict)`.
- **Dampak bagi Pemilik & Teknis**: Perubahan pada `trade_trigger.py` dan `usd_strength_proxy.py` tidak terverifikasi otomatis oleh CI.
- **Blueprint Perbaikan Konkret**: Hapus `snapshots.py` (orphan 0 prod & 0 test), tambahkan unit test + uji anti-look-ahead untuk `trade_trigger.py` & `usd_strength_proxy.py`, dan gunakan `default_factory=dict` pada `HarnessDiff`.

---

## 5. Daftar Modul *Orphan*, *Dead Code*, dan Duplikat yang Wajib Dihapus / Dikonsolidasikan di Fase 2

### 5.1 Daftar File *Orphan* & Komponen *Unwired / Dead Code*

| # | File / Simbol | LOC | Prod Callers | Test Callers | Masalah / Status Forensik | Disposisi Konkret |
|---|---|---:|---:|---:|---|---|
| 1 | [domain/entities/snapshots.py](file:///D:/monika/src/monika/domain/entities/snapshots.py) | 146 | 0 | 0 | **100% Orphan total** (0 produksi, 0 test). | **HAPUS** seluruh file dan ekspornya. |
| 2 | [domain/execution/base.py](file:///D:/monika/src/monika/domain/execution/base.py) | 25 | 0 | 1 | Shim deprecated kosong menuju `broker_plugin.py`. | **HAPUS** setelah memigrasikan 1 file test. |
| 3 | [domain/execution/state_machine.py](file:///D:/monika/src/monika/domain/execution/state_machine.py) | 145 | 0 | 2 | 0 direct prod caller; menduplikasi `Order.transition_to` & membuang fill metadata. | **HAPUS**; pertahankan 1 state machine kanonik di `domain/entities/order.py`. |
| 4 | [domain/market/direction.py](file:///D:/monika/src/monika/domain/market/direction.py) | 34 | 0 | 1 | Enum/normalisasi arah yang tidak pernah dipakai oleh `PositionSizer`, `RiskGate`, atau `RegimeClassifier` (sehingga memicu 4 bug case-sensitivity!). | **SAMBUNGKAN** sebagai helper normalisasi tunggal `normalize_direction()` di seluruh Fase 2 (`PositionSizer`, `RiskGate`, `portfolio_checks`, `regime_classifier`). |
| 5 | [domain/ports/event_publisher.py](file:///D:/monika/src/monika/domain/ports/event_publisher.py) | 32 | 0 | 1 | Orphan port + membocorkan parameter `session` SQLAlchemy ke kontrak domain. | **HAPUS** (atau desain ulang bersih tanpa `session` hanya jika benar-benar dipakai). |
| 6 | [domain/ports/harness_ports.py](file:///D:/monika/src/monika/domain/ports/harness_ports.py) | 40 | 0 | 1 | Orphan port yang tidak dipakai oleh `application/agent/harness/`. | **HAPUS** (audit ulang di Fase 7 jika harness perlu port). |
| 7 | [domain/risk/crypto_audit_ledger.py](file:///D:/monika/src/monika/domain/risk/crypto_audit_ledger.py) | 249 | 0 | 1 | Diiklankan di `PRD.md` FR-4.4, namun 0 caller produksi, menulis langsung ke disk, & memakai unkeyed SHA-256. | **PINDAHKAN KE `infrastructure/storage/`** dengan HMAC-SHA256 dan **SAMBUNGKAN** ke jalur `ExecutionService` via port (atau hapus dari `PRD.md` dengan persetujuan pemilik). |
| 8 | [domain/risk/invariants/state_immutability_invariant.py](file:///D:/monika/src/monika/domain/risk/invariants/state_immutability_invariant.py) | 64 | 0 | 1 | 0 direct prod caller; tidak pernah dipanggil oleh LangGraph nodes. | **SAMBUNGKAN** ke LangGraph checkpointing di Fase 7 atau **HAPUS** bila digantikan `frozen=True`. |
| 9 | `PortfolioOptimizer` ([portfolio_optimizer.py](file:///D:/monika/src/monika/domain/risk/portfolio_optimizer.py#L90-L537)) | ~447 | 0 | 2 | Seluruh kelas optimizer (L90–537) punya **0 prod callers** (hanya fungsi helper `get_asset_group` yang dipakai 2 file prod); `group_caps` rusak (`PROOF 4`); docstring bohong soal solver ke-5. | **EKSTRAK** `get_asset_group` ke `instrument_identity.py` / `instruments.py`, lalu **PERBAIKI & SAMBUNGKAN** atau **ARSIPKAN/HAPUS** kelas `PortfolioOptimizer`. |
| 10 | `RiskGate.data_provider()` ([risk_gate.py](file:///D:/monika/src/monika/domain/risk/risk_gate.py#L232-L238)) | 7 | 0 | 0 | Refactor Hexagonal setengah jalan — `SqlAlchemyRiskRepository` sudah terpasang di `bootstrap.py:405`, tapi tidak pernah dipanggil. | **SAMBUNGKAN** untuk menggantikan seluruh 154 operasi SQLAlchemy di `RiskGate` & 4 evaluator. |
| 11 | `InstrumentRegistryProtocol` & `ApprovalTransportProtocol` ([domain/risk/ports.py](file:///D:/monika/src/monika/domain/risk/ports.py#L180-L202)) | 23 | 0 | 0 | Protokol mati di `domain/risk/ports.py`. | **PINDAHKAN** ke `domain/ports/` bila disambungkan, atau **HAPUS**. |
| 12 | `IPostTradeInspectionPlugin` ([risk_rule_plugin.py](file:///D:/monika/src/monika/domain/risk/risk_rule_plugin.py#L75-L89)) | 15 | 0 | 0 | Kontrak plugin tanpa runner di `ModularRiskRegistry`. | **TAMBAHKAN RUNNER** atau **HAPUS**. |
| 13 | Dead branches & dead attributes: `DB_RISK_STATE_ERROR` (`risk_gate.py:989-1009`), `if spec is None:` (`position_sizing.py:1337-1338`), `.rstrip("m")` (`market_checks.py`), `EvidenceFirstVerifier.max_risk_per_trade_pct`, `BoundedMandate.max_daily_drawdown_pct`, `_global_approval_hub`, `domain/models_resolver.py` | ~180 | N/A | N/A | Kode mati akibat *swallowed exception*, fallback selalu non-None, atau fitur tidak tersambung. | **AKTIFKAN** guard fail-closed yang mati (`DB_RISK_STATE_ERROR`, `spec is None`, `max_risk_per_trade_pct`, `max_daily_drawdown_pct`), dan **HAPUS** `_global_approval_hub` serta `models_resolver.py` pasca-migrasi port. |

### 5.2 Matriks Konsolidasi Duplikasi Lintas-Layer & Internal Domain

| # | Konsep / Tanggung Jawab | Modul Duplikat / Saling Bertabrakan | Sumber Kebenaran Kanonik (*Target Single Source of Truth*) |
|---|---|---|---|
| 1 | **Approval Transport** | [domain/risk/approval_transport.py](file:///D:/monika/src/monika/domain/risk/approval_transport.py) vs [infrastructure/brokers/approval_transport.py](file:///D:/monika/src/monika/infrastructure/brokers/approval_transport.py) | Kontrak `Protocol` + DTO di `domain/ports/approval.py`; implementasi HMAC-SHA256 & HTTP/Telegram transport hanya di `infrastructure/brokers/approval_transport.py`. |
| 2 | **Korelasi Portofolio & Pasar (4 Modul)** | [domain/market/dynamic_correlation.py](file:///D:/monika/src/monika/domain/market/dynamic_correlation.py), [domain/risk/correlation_matrix.py](file:///D:/monika/src/monika/domain/risk/correlation_matrix.py), [domain/risk/portfolio_correlation_gate.py](file:///D:/monika/src/monika/domain/risk/portfolio_correlation_gate.py), [application/analysis/calculators/rolling_correlation_calculator.py](file:///D:/monika/src/monika/application/analysis/calculators/rolling_correlation_calculator.py) | Satu mesin korelasi murni di `domain/risk/correlation_matrix.py` (dengan data feed via `MarketDataPort`), dipakai bersama oleh `portfolio_correlation_gate.py` dan layer `application`. Hapus/konsolidasikan `dynamic_correlation.py` & `rolling_correlation_calculator.py`. |
| 3 | **Regime Classification (4+ Modul)** | [domain/macro/regime_classifier.py](file:///D:/monika/src/monika/domain/macro/regime_classifier.py), [application/analysis/calculators/regime_classifier.py](file:///D:/monika/src/monika/application/analysis/calculators/regime_classifier.py) (shim ke `technical_regime_calculator.py`), `hmm_regime.py`, `domain/indicators/regime_detector.py` | Pisahkan penamaan tegas: `MacroRegimeClassifier` (`domain/macro/regime_classifier.py`) khusus rezim makro (DXY/Real Yield), hapus shim `application/analysis/calculators/regime_classifier.py`, dan satukan technical/HMM regime di Fase 3/8. |
| 4 | **Domain Ports (2 Lokasi)** | [domain/ports/*](file:///D:/monika/src/monika/domain/ports/__init__.py) (9 file) vs [domain/risk/ports.py](file:///D:/monika/src/monika/domain/risk/ports.py) (265 LOC) | Konsolidasikan seluruh port di `src/monika/domain/ports/`; hapus service locator global di `domain/risk/ports.py`. |
| 5 | **Broker Interface (3 Kontrak)** | `BrokerPort` ([domain/ports/execution.py](file:///D:/monika/src/monika/domain/ports/execution.py)), `BrokerPlugin` ([domain/execution/broker_plugin.py](file:///D:/monika/src/monika/domain/execution/broker_plugin.py)), `broker_client_factory` ([domain/risk/ports.py](file:///D:/monika/src/monika/domain/risk/ports.py)) | Satu `BrokerPort` kanonik di `domain/ports/execution.py` dengan return type `PositionEntity`/`OrderEntity`. |
| 6 | **Instrument Specs (6 Tabel)** | `risk/instruments/instruments.py`, `execution/broker_plugin.py`, `market/instrument_identity.py`, `market/playbook_screener.py`, `execution/order_emulator.py`, `risk/evaluators/execution_checks.py` | Satu katalog di `domain/risk/instruments/instruments.py` + `canonical_symbol()` di `instrument_identity.py`, di-override secara dinamis oleh spec live broker. Hapus 4 tabel duplikat lainnya. |
| 7 | **Position Sizing Math (3 File / 2 Fungsi Raksasa)** | `PositionSizer.calculate()` vs `calculate_with_session()` ([position_sizing.py](file:///D:/monika/src/monika/domain/risk/position_sizing.py)), [position_math.py](file:///D:/monika/src/monika/domain/risk/position_math.py), [sizing_calculator.py](file:///D:/monika/src/monika/domain/execution/sizing_calculator.py) | Satu core `Decimal` math di `position_math.py` + satu pure engine `PositionSizer.calculate()` (wrapper tipis untuk data fetch); ubah `sizing_calculator.py` menjadi `LotTrancheNormalizer` berbasis `Decimal`. |
| 8 | **Order State Machine (3 Tempat)** | [order.py](file:///D:/monika/src/monika/domain/entities/order.py), [order_status.py](file:///D:/monika/src/monika/domain/entities/order_status.py), [state_machine.py](file:///D:/monika/src/monika/domain/execution/state_machine.py) | Enum & tabel transisi di `order_status.py`; metode transisi tunggal di `OrderEntity.transition_to()` (`order.py`); hapus `state_machine.py`. |
| 9 | **`get_trading_day_start` (2 Tempat)** | [risk_gate.py](file:///D:/monika/src/monika/domain/risk/risk_gate.py#L95-L120) vs [evaluators/base.py](file:///D:/monika/src/monika/domain/risk/evaluators/base.py#L30-L55) | Satu fungsi sadar DST NY (`America/New_York`) di `domain/market/session_info.py`. |
| 10 | **Indikator Teknikal di `PlaybookScreener`** | [playbook_screener.py](file:///D:/monika/src/monika/domain/market/playbook_screener.py#L240-L430) (EMA, RSI, ATR, Stoch, BB, fake Supertrend) | Delegasikan 100% ke `domain/indicators/` & Rust `monika_core_rs`. |

---

## 6. Rekomendasi Kontrak `.importlinter`, Guard AST CI & Pengujian Baru untuk Mengunci Perbaikan Fase 2

### 6.1 Penguatan `.importlinter` & Penegakan AST Purity di CI

Karena `lint-imports` tidak dapat mendeteksi `importlib.import_module(...)` maupun pustaka pihak ketiga yang belum didaftarkan di kontrak, tambahkan **dua lapisan kunci permanen di CI**:

1. **Tambahkan kontrak berikut ke `.importlinter`** (setelah migrasi SQLAlchemy dari `domain/` ke `RiskDataProviderProtocol` selesai):
   ```ini
   [importlinter:contract:domain_no_persistence_or_io_libs]
   name = Domain layer must not import persistence, broker, or network libraries
   type = forbidden
   source_modules =
       monika.domain
   forbidden_modules =
       sqlalchemy
       alembic
       aiohttp
       requests
       MetaTrader5
       httpx
   ```
2. **Tambahkan skrip CI wajib `scripts/check_domain_purity.py`** (dijalankan di `.github/workflows/ci.yml` berdampingan dengan `lint-imports`) yang memindai AST seluruh `src/monika/domain/**/*.py` dan **FAIL BUILD (exit 1)** bila menemukan:
   - Pemanggilan `importlib.import_module` atau `__import__` dengan target `monika.infrastructure` / `monika.application` / `monika.interfaces` (atau impor dinamis tanpa whitelist).
   - Impor `sqlalchemy`, `sqlite3`, `unittest.mock`, `os.fsync`, atau pemanggilan built-in `open(` / `Path.write_*` / `Path.read_*` di dalam `src/monika/domain/`.
   - Pendeteksian string `"Mock"` / `"MagicMock"` / `"AsyncMock"` di dalam kode produksi `src/monika/`.
   - Penggunaan `datetime.now()` / `datetime.utcnow()` tanpa `UTC` atau tanpa `clock` di `src/monika/domain/`.
   - Penggunaan `Decimal(float_var)` langsung (wajib `Decimal(str(...))`) dan penggunaan `round(` pada kalkulasi lot volume (wajib `ROUND_DOWN`).

### 6.2 Strategi Pengujian Baru & Simulasi Paritas Produksi (Gate 11)

Untuk memastikan seluruh 13 temuan `CRITICAL` dan 10 temuan `HIGH` mustahil terulang kembali:

1. **Property-Based Tests (`hypothesis`) — `tests/domain/test_fortress_invariants_property.py`**:
   - **Sizing & Rounding Invariants**: Untuk semua kombinasi `equity` (`10`..`1e7`), `entry`, `sl`, `tp`, `direction in {"buy", "BUY", "Buy", "sell", "SELL", "LONG", "SHORT", "invalid"}`, dan `NaN`/`Inf`/`0`/`-1`:
     - Posisi dengan SL/TP terbalik (`BUY` saat `sl >= entry` atau `tp <= entry`, dan sebaliknya) **HARUS selalu `is_valid=False, recommended_lots=0`**.
     - `recommended_lots` selalu kelipatan eksak `volume_step`, selalu dibulatkan ke bawah (`<= unrounded_lots`), tidak pernah melebihi `max_lot_per_symbol`, dan `actual_risk_usd <= equity * max_risk_pct + 1e-6` bahkan setelah `volatility_parity` & `ModularRiskRegistry.apply_dynamic_sizing()`.
     - Setiap input `NaN`/`Inf`/`<= 0` pada `avg_atr`, `equity`, `entry`, `sl`, `spread` selalu menghasilkan penolakan fail-closed.
   - **Portfolio & Correlation Invariants**:
     - `PortfolioOptimizer.solve_turnover_aware()` **HARUS** memenuhi `sum(weights[grp]) <= group_caps[grp] + 1e-6` untuk setiap grup sektor.
     - `check_correlation_exposure` harus identik hasilnya untuk `direction="BUY"` dan `direction="buy"`.
     - `DynamicCorrelationMatrix` tidak boleh memicu `is_fused=True` untuk portofolio dengan 100% pasangan hedge (`portfolio_heat == 0`).
2. **Matriks Uji *Fail-Closed* untuk Seluruh 35 Cek `RiskGate` — `tests/risk/test_risk_gate_35_fail_closed.py`**:
   - Satu test parametrized untuk setiap cek `#0`–`#35` pada Tabel 3.7 dengan injeksi kesalahan nyata: `session` melempar `OperationalError`, `mt5_client` melempar `TimeoutError`/`ConnectionError`, `equity=0`/`NaN`, `VIX` basi `>3 hari`, `spread=45 pts` vs batas `10 pts`, `analysis.action="close"` pada `direction="BUY"`, `TradeProposal` mutation attempt (`ValidationError`/`FrozenInstanceError`), `stop_loss=0.0` pada `assert_risk_gate_invariants`, dan `ticket=999999` pada `EvidenceFirstVerifier.post_execution_reconciliation()`.
3. **Perbaikan Determinisme Clock (Baseline Red Fix)**:
   - Suntikkan `FixedClock` pada [test_hybrid_phase_ab_gates.py](file:///D:/monika/tests/risk/test_hybrid_phase_ab_gates.py#L644) dan seluruh 28 file test lainnya yang memanggil `datetime.now()`, sehingga test lulus 100% pada pukul 00:00 hingga 23:59 UTC tanpa bergantung jam dinding.
4. **Simulasi Paritas Produksi End-to-End (Gate 11 — `AGENTS.md §5.7`)**:
   - Setelah setiap gelombang perbaikan P0/P1, jalankan simulasi non-mock di `scratch/verify_fase2_fortress_e2e.py` yang menghubungkan komponen produksi asli:
     `TradeProposal (frozen)` -> `PositionSizer (Decimal + live/sim spec)` -> `RiskGate tunggal (dengan ModularRiskRegistry.get_instance() + SqlAlchemyRiskRepository di atas SQLite in-memory + FlashCrashDetector + SimulatedBrokerAdapter)` -> `BracketOptimizer` -> `EvidenceFirstVerifier (pre + post reconciliation)` -> `PendingActionManager (boot reconcile saat broker disconnect)`.
   - Skenario wajib lulus 100% dalam 1 eksekusi simulasi:
     1. Order normal valid -> lot dibulatkan `ROUND_DOWN`, disetujui, tereksekusi di `SimulatedBrokerAdapter`, terrekonsiliasi `verified=True`.
     2. Serangan bypass Plane 1 (`direction="BUY"` + `analysis.action="close"`, `metadata["risk_pct"]=0.01` dengan lot 10.0, `metadata["macro_gate_exempt"]=True`) -> **100% DITOLAK**.
     3. Kegagalan infrastruktur (DB drop, broker timeout, spread 45 pts, `NaN` ATR/equity/DXY, kill-switch aktif + `/resume` menghapus flag) -> **100% FAIL-CLOSED** tanpa posisi yatim piatu, tanpa double-modify SL, dan tanpa pelanggaran batas drawdown.

### 6.3 Peta Jalan Eksekusi Perbaikan Fase 2 (Urutan Prioritas Aman)

| Prioritas | Cakupan Temuan | Prasyarat / Tujuan |
|---|---|---|
| **P0 — Keselamatan Modal Darurat (Wajib Sebelum Live)** | `[F2-CRIT-02]`, `[F2-CRIT-03]`, `[F2-CRIT-04]`, `[F2-CRIT-05]`, `[F2-CRIT-06]`, `[F2-CRIT-07]`, `[F2-CRIT-08]`, `[F2-CRIT-09]`, `[F2-CRIT-10]`, `[F2-CRIT-11]`, `[F2-CRIT-12]`, `[F2-CRIT-13]` | Menutup seluruh 16 bug *fail-open* & salah hitung ukuran/korelasi/verifikasi yang terbukti secara empiris (`PROOF 1`–`PROOF 16`). |
| **P1 — Integritas Operasional, Keamanan & Kejujuran Metrik** | `[F2-HIGH-01]`, `[F2-HIGH-02]`, `[F2-HIGH-03]`, `[F2-HIGH-05]`, `[F2-HIGH-06]`, `[F2-HIGH-07]`, `[F2-HIGH-09]`, `[F2-HIGH-10]` | Memperbaiki HMAC/mandat, paritas paper-live, race SL & `asyncio.timeout`, kill-switch `/resume`, metrik drawdown jujur, sinkronisasi YAML/AST docs, dan memulihkan test suite baseline ke hijau deterministik. |
| **P2 — Kemurnian Domain Sejati & Konsolidasi Duplikasi** | `[F2-CRIT-01]`, `[F2-HIGH-04]`, `[F2-HIGH-08]`, `[F2-MED-03]`, `[F2-MED-05]`, `[F2-MED-06]` + seluruh Tabel 5.1 & 5.2 | Memutus 100% SQLAlchemy & `importlib` dari `domain/` via `RiskDataProviderProtocol`, menghapus `models_resolver.py`, menyatukan 1 `RiskGate` di `bootstrap.py`, dan menghapus seluruh file orphan & duplikat. |
| **P3 — Dekomposisi God Files, DST, RingBuffer & Hygiene** | `[F2-MED-01]`, `[F2-MED-02]`, `[F2-MED-04]`, `[F2-LOW-01]`..`[F2-LOW-04]` + Gate CI Bagian 6.1 & 6.2 | Mengunci kemurnian domain dengan `.importlinter` + `check_domain_purity.py` + `hypothesis` suite + Gate 11 E2E simulation. |

---

*Akhir Laporan Audit Forensik Fase 2 — Seluruh 71/71 file (18.127 LOC) telah dipindai AST, dibaca langsung 100%, dan diverifikasi secara read-only tanpa memodifikasi kode produksi.*
