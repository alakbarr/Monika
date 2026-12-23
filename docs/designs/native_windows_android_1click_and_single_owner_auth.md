# Architectural Design & Multi-Session Execution Blueprint: Single-Owner Auth, Monika Native Apps (Windows & Android), VPS/Hybrid & 1-Click Installer

> **Feature**: `native_windows_android_1click_and_single_owner_auth`
> **Version**: 4.1 (Multi-Session Zero-Guesswork Engineering Spec — Empirically Validated Across 10 Live Iterations, 49 Verified Gaps, $0/Month Infrastructure)
> **Status**: `Fase 6 Complete (S6-A Complete — All 14 Sessions Implemented)` *(S0-A, S0-B, S0-C, S1-A, S1-B, S1-C, S2-A, S2-B, S3-A, S3-B, S4-A, S4-B, S5-A, S6-A selesai `[x]`; seluruh Fase 0–6 tuntas)*
> **Target Subsystems**: `core/{paths,config,security,native}`, `domain/ports`, `application/{agent,analysis,diagnostics,execution,orchestrator,scheduler,services}`, `infrastructure/{brokers,database,network}`, `interfaces/{dashboard,cli,gateway,telegram}`, `frontend`, `apps/monika-native`, `installer`, `deploy`, `.github/workflows`
> **Author**: Antigravity Core Architecture Team
> **Date**: 2026-12-09
> **Parent Authority**: [PRD.md](../../PRD.md), [AGENTS.md](../../AGENTS.md), [DESIGN.md](../../DESIGN.md), [`.importlinter`](../../.importlinter), [test_layer_contracts.py](../../tests/architecture/test_layer_contracts.py)

---

## 0. Multi-Session Handoff Protocol, Progress Tracker & Quick-Start

Dokumen ini adalah **Single Source of Truth (SSoT)** yang dirancang agar setiap sesi AI baru (dengan **zero prior context**) dapat mengeksekusi tepat 1 sesi (`S0-A` s/d `S6-A`) dari awal sampai commit hijau tanpa perlu menebak ulang keputusan arsitektur, nama tabel, skema API, file target, atau perintah verifikasi CI.

### 0.1 Aturan Wajib Setiap Sesi Pelaksana
1. **Jangan pernah menjalankan `git add .` atau `git add -A`** — selalu stage eksplisit (`git add <file1> <file2>`) agar perubahan paralel lain di working tree tidak pernah ikut ter-commit.
2. **Jangan pernah mengedit kode produksi sebelum pemilik memberi persetujuan eksplisit** untuk Gate di §5 (penghapusan/migrasi test khusus 3-role RBAC di Fase 0 sesuai `AGENTS.md §2` dan penambahan dependensi gratis di §5 sesuai `AGENTS.md §5.8`).
3. **Eksekusi ketat sesuai urutan sesi** (`S0-A` → `S0-B` → ... → `S6-A`); setiap sesi diakhiri tepat 1 commit bisect-safe dan seluruh gate relevan hijau terhadap baseline.
4. **Update Master Progress Tracker (§0.2)** pada akhir setiap sesi: ubah `[ ]` → `[x]` dan catat commit hash singkatnya di file ini.
5. **Jalankan gate berat secara sekuensial** (`pyright`, full `pytest`, Playwright E2E — jangan bersamaan pada host `<=16 GB` RAM sesuai `AGENTS.md §7`). Gunakan PowerShell 5.1 (`;`, bukan `&&`/`||`) dan `venv\Scripts\python.exe`.
6. **Invarian Keselamatan Finansial Mutlak (`AGENTS.md §1`)**:
   - `RiskGate` (`src/monika/domain/risk/risk_gate.py`) dan Paper Graduation Gate (FR-5.3) **TIDAK BOLEH** dilonggarkan atau dibypass.
   - `paper_trading.enabled: true` **WAJIB** menjadi default mutlak pada semua instalasi baru (baik `Trial` maupun `Full`).
   - **Fail-closed, never fail-open** di seluruh jalur auth, lease, tunnel, broker gateway, reconciler, dan sizing.
   - **ZERO public HTTP port binding** (`0.0.0.0:8000` dilarang; binding hanya `127.0.0.1` + interface Tailscale `100.x.y.z` / LAN TLS pinned `8443` dengan firewall Private-Profile-Only).
   - **Kill-Switch (`POST /api/v1/kill`)** harus tetap responsif (`<10 ms` ESTOP latch, `<500 ms` warm HTTP response) tanpa hambatan blocking/auth baru.
   - **Zero `# pragma: no cover`, `# type: ignore`, `# noqa`** (`test_layer_contracts.py` mengunci allowlist `# pragma` di angka `0`). Pertahankan **100% statement+branch coverage** backend (`src/monika/`) dan **100% V8 coverage** frontend.

### 0.2 Grafik Dependensi & Master 14-Session Progress Tracker

```mermaid
flowchart LR
    S0A["S0-A<br>Backend Single-Owner Auth"] --> S0B["S0-B<br>Frontend Clean RBAC"]
    S0B --> S0C["S0-C<br>PRD & Parity Docs"]
    S0C --> S1A["S1-A<br>Portability & Non-Block Boot"]
    S1A --> S1B["S1-B<br>Migration 0010 & Guards"]
    S1B --> S1C["S1-C<br>Onboarding, EA & Trial->Full"]
    S1C --> S2A["S2-A<br>FE Fonts, Bridge & Multi-Node"]
    S2A --> S2B["S2-B<br>Onboarding Hub & Mobile UI"]
    S2B --> S3A["S3-A<br>Tauri Desktop Core"]
    S3A --> S3B["S3-B<br>Supervisors & VPS Session-1"]
    S3B --> S4A["S4-A<br>19-Method Split Gateway"]
    S4A --> S4B["S4-B<br>1-Click Installer & VPS"]
    S4B --> S5A["S5-A<br>Android Native APK"]
    S5A --> S6A["S6-A<br>Gate 11 Sim & $0 CI Release"]
```

| Sesi | Fase | Judul & Deliverable Utama | Prasyarat | Status | Commit Hash |
|---|---|---|---|---|---|
| **S0-A** | Fase 0 | Backend: Cabut 3-Role RBAC & `SafeModeManager` → Binary Single-Owner Auth (`auth.py`, `http_auth.py`, `middleware.py`, 31 routes, 5 WS, `gateway`, `pairing_service`, schemas, backend tests) | Sign-off §5.1 | `[x]` | `ad655994` |
| **S0-B** | Fase 0 | Frontend: Regenerasi OpenAPI + bersihkan 39 file non-test, 20 unit test, `AppPreferencesTab.tsx`, & 2 Playwright E2E spec + `start_e2e_server.py` | `S0-A` | `[x]` | `ad655994` |
| **S0-C** | Fase 0 | Docs & Parity: Update `PRD.md`, `scripts/simulate_websocket_handshake.py`, regenerasi `INDEX.md`/`STRUCTURE.md`, verifikasi Gate 7 | `S0-B` | `[x]` | `8a8826af` |
| **S1-A** | Fase 1 | Core Portability & Non-Blocking Boot: Fix 16 file path `MONIKA_HOME`/`PACKAGE_ROOT`, fix `_dashboard_lifespan` non-blocking (`G41`), programmatic Alembic (`G44`), Onboarding Standby Mode + Watchdog disarm (`G17`/`G34`), `PID_FILE` cmdline guard (`G40`), Dual-Socket Uvicorn (`G49`) | `S0-C` | `[x]` | `381226e3` |
| **S1-B** | Fase 1 | DB Migration `0010` + Device Auth & Anti-Double-Order: 4 tabel (`paired_devices` tanpa role, `pairing_challenges`, `account_execution_leases`, `onboarding_state`), 2 Domain Ports, Device Token `mkd_*` + 4-channel WS revoke (`G24`), `X-Monika-Target-Node-Id` 409 (`G36`), MT5 `N:<4-hex>\|` Reconciler (`G37`/`G46`), `telegram.polling_enabled` 3-sisi (`G23`/`G48`) | `S1-A` | `[x]` | `88e90caf` |
| **S1-C** | Fase 1 | Onboarding & Remote APIs + EA Installer + Trial→Full Engine: `ea_installer.py` (UTF-16 `origin.txt`), `remote_tunnel_manager.py` (ECDSA P-256 + Tailscale + CF), `onboarding_wizard_service.py` (+ `models.yaml` reconcile + `upgrade_trial_to_full` 87 tabel/3 `TSVECTOR`/74 `setval`), `remote_device_service.py`, `node_coordination_service.py` (Allowlist Sync `G45`), 20 routes + OpenAPI sync | `S1-B` | `[x]` | `359e5e1f` |
| **S2-A** | Fase 2 | Frontend Core Native & Multi-Node: Bundel 3 font lokal (`G42`), `nativeBridge.ts` (DI 100% V8 + global interceptor `<a target="_blank">`/`blob:`/clipboard `G47`), `nodeRegistry.ts` + Atomic Node Switch (`AbortController` + reset `UNVERIFIED` + idle 0-node `G36`), migrasi 5 file API/WS | `S1-C`, Sign-off §5.2 | `[x]` | `b23d20d8` |
| **S2-B** | Fase 2 | Frontend Onboarding Hub, Node Switcher & Mobile Remote UI: 4-Step Guided Setup + live 2s EA poll + Spotlight Tour, Node Switcher + Sync ke VPS + Remote Devices QR 185B, Mobile-First 5-Tab Shell (`Slide-to-Kill` + Biometric) + 100% Vitest V8 + Desktop & Mobile Playwright E2E | `S2-A` | `[x]` | `3a73236b` |
| **S3-A** | Fase 3 | Tauri v2 Desktop Shell Core (`apps/monika-native/`): Scaffolding Rust/Tauri v2, `.gitignore` & `ruff.exclude` (`G49`), `keystore.rs` (DPAPI Auto-Auth `G30`), `pinned_transport.rs` (`rustls` ECDSA pin & WireGuard `G21`/`G38`), `tray.rs` (Close-to-Tray) | `S2-B`, Sign-off §5.2 | `[x]` | `afbdca0e` |
| **S3-B** | Fase 3 | Rust Supervisors & Windows VPS Autostart: `engine_supervisor.rs` (auto-port `8000..8099`, graceful stop pre-update `G29`/`G39`), `postgres_supervisor.rs` (auto-port `5433..5499`, Win32 64-bit `CreateRestrictedToken` / `monika_pg` `G32`, `max_wal_size=512MB` `G40`), `tunnel_supervisor.rs`, `vps_autostart.rs` (Task Scheduler `/it` + AutoLogon `G20`, Private-Only LAN firewall `G47`) | `S3-A` | `[x]` | `1d0c7106` |
| **S4-A** | Fase 4 | Split Execution 19-Metode Gateway: Fix fail-closed `is_connected()` & lengkapi 8 metode hilang di `MT5RemoteGatewayAdapter` (`G43`), bangun `mt5_gateway_server.py` + EA Heartbeat & Command Relay (`G13`/`G26`) | `S3-B` | `[x]` | `e625c931` |
| **S4-B** | Fase 4 | 1-Click Windows Installer & VPS Unattended: `build_runtime_bundle.py` (Python 3.14 lean ~240–290 MB + 9 `config_seed/` + PG16 Portable + `vector.dll` + `VC_redist.x64.exe`), NSIS `hooks.nsh` 1-layar (`Trial`/`Full` + `PC Lokal`/`VPS 24/7`/`Remote Saja`, uninstall jaga data), `install_vps_headless.ps1`, `deploy/install_vps.sh --unattended` (cetak QR & kode pairing), slim `pyproject.toml`/`requirements.txt` | `S4-A`, Sign-off §5.2 | `[x]` | `617991c2` |
| **S5-A** | Fase 5 | Android Native Remote App (Tauri v2 Android): `gen/android/`, `remote_bridge.rs` (BiometricPrompt + `onResume` >5m re-lock, QR scanner 185B, local notif, Android Keystore), izin minimal `AndroidManifest.xml`, uji failover Wi-Fi↔4G/5G & build APK/AAB | `S4-B` | `[x]` | `7c677345` |
| **S6-A** | Fase 6 | Hardening, Gate 11 Simulation, CI Release & Docs Sync: `scratch/verify_hybrid_remote_parity.py`, `.github/workflows/release-native.yml` ($0 + CI MSVC `pgvector` + SignPath OSS + `latest.json`), update `PRD.md` (FR-12) & `DESIGN.md` (4 permukaan), verifikasi penuh Gates 1–12 & Clean Windows VM / Android test | `S5-A` | `[x]` | `bb299f44` |

### 0.3 Template Prompt Cepat untuk Melanjutkan di Sesi Baru
Pemilik cukup menyalin prompt berikut pada sesi obrolan baru:
```text
Baca docs/designs/native_windows_android_1click_and_single_owner_auth.md dan cek Progress Tracker (§0.2).
Saya menyetujui Gate §5 untuk sesi ini.
Eksekusi tepat sesi berikutnya yang masih `[ ]` (misal: S0-A) sesuai spesifikasi §4 & playbook §6, jalankan seluruh verification gate sesi tersebut, update checkbox + commit hash di dokumen ini, commit secara eksplisit (tanpa `git add .`), dan berikan laporan akhir sesuai AGENTS.md §8.
```

---

## 1. Keputusan Arsitektur Terkunci (Biaya Infrastruktur: **$0 / Bulan**)

| # | Area Keputusan | Keputusan Terkunci | Biaya | Dasar Verifikasi |
|---|---|---|---|---|
| **0** | **Model Akses** | **Cabut Total 3-Role RBAC (`VIEWER`/`OPERATOR`/`ADMIN`) & `SafeModeManager`** → **Binary Single-Owner Auth** (`Owner = 100% akses` vs `Unauthenticated = 401`) | **$0** | Monika adalah produk personal single-owner (`MT5_ACCOUNT` tunggal, `TRADING_SOUL.md` tunggal, `owner_principal_id = "owner"`). Menghapus ~155 file kompleksitas RBAC dan menghilangkan dropdown role saat scan QR Android. |
| **1** | **Makna `Trial` vs `Full`** | **Teknis Sesuai Codebase Eksisting** (`Trial`: SQLite zero-config + Paper Trading aman + Native App penuh; `Full`: PostgreSQL 16 + `pgvector` otomatis + siap VPS/Live + Hybrid Sync + upgrade 1-klik `Trial → Full`, tanpa lisensi berbayar) | **$0** | Ditetapkan pemilik; selaras dengan `settings.py:690-736`, `db.py:189-204`, `startup_checks.py:268`, dan `upgrade.py`. |
| **2** | **Framework Native** | **Tauri v2 Unified** (Windows WebView2 + Android APK + Mobile-First Remote Shell di `frontend/src/components/mobile/`) | **$0** (MIT/Apache-2.0) | Rust `1.94.1` & `monika_core_rs` (124/124 test) sudah aktif di host & CI; seluruh plugin resmi Tauri v2 gratis; RAM idle ~45–70 MB (ideal di VPS 4 GB); 0 duplikasi `DESIGN.md` & OpenAPI types. |
| **3** | **Remote Transport & Push** | **Tailscale Free Personal** (zero-click WireGuard `100.x.y.z` via Rust HTTP/WS + auto-upgrade MagicDNS Let's Encrypt `*.ts.net`) + **LAN Direct (ECDSA P-256 `rustls` SHA-256 Pin)** + opsional **Cloudflare Named Tunnel**; Push = Local Notif + **Telegram Bot bawaan Monika** (default $0), opsi masa depan FCM ($0) via Cloudflare Worker ($0, 100k req/hari) | **$0/bln** | Tailscale Free Personal: 6 user, unlimited devices, 50 tagged VPS, MagicDNS HTTPS gratis. Cloudflare Named Tunnel: $0, 1.000 tunnel, WS penuh. Telegram Bot sudah ada ($0, zero Firebase key leak). |
| **4** | **Mode Hybrid (VPS + PC Lokal)** | **Multi-Node Control Plane** (1-klik pindah & Allowlist Config Sync) + **3-Layer Anti-Double-Order** (Shared DB + Peer Lease + MT5 Comment `N:<4-hex>\|`) + **Atomic Node Switch** (`X-Monika-Target-Node-Id` 409) + **Telegram Single-Poller** + **Split Execution (19-metode Gateway + EA Relay)** | **$0** | Menutup semua pola pemakaian (PC Lokal saja, Full VPS, VPS + PC Lokal bersamaan, Split AI di Linux VPS + MT5 di PC Windows) secara fail-closed. |
| **5** | **CI/CD, Hosting & Signing** | **GitHub Actions + GitHub Releases (`latest.json`) + SignPath Foundation** (repo publik MIT) | **$0** | `pyproject.toml` berlisensi MIT: GitHub Actions public unlimited gratis, GitHub Releases 2 GB/aset gratis, SignPath OSS Windows Code Signing gratis. *(Repo private tetap $0 via kuota gratis + unsigned SHA-256 & APK sideload.)* |

---

## 2. Log Bukti 10 Iterasi Pengujian Empiris Nyata

Seluruh angka dan batasan di dokumen ini diverifikasi melalui **10 iterasi probe empiris nyata** pada sandbox terisolasi tanpa memodifikasi kode `D:\monika`:

| Iterasi | Probe Empiris | Bukti Terukur / Temuan Kritis |
|---|---|---|
| **1** | Cold-boot `MONIKA_HOME` + foreign CWD, DPAPI CredMan, MT5 host `origin.txt`, ORM 87 tabel, RBAC couplings, WebView hazards | `alembic` dari CWD asing gagal (`No 'script_location'`); `EnvFileManager` menunjuk `D:\Monika\.env`; MT5 `origin.txt` host asli ber-encoding **UTF-16 BOM** berisi path folder (`C:\Program Files\FBS MetaTrader 5`), bukan `.exe`; DPAPI CredMan 600B lulus; ORM memiliki **87 tabel**, **74 integer PK** butuh `setval()`, **3 `TSVECTOR`**; Frontend punya 4 `<a target="_blank">`, 3 `blob:` downloads, 3 clipboard; CORS `tauri.localhost` → `400 ACAO: None`. |
| **2** | Closure dependensi `packaging.requirements` + `StartupChecker` terisolasi + `alembic.ini` | Full Core = **1.958,0 MB** (180 paket) → Lean Tier 1 (tanpa `llmlingua`, `claude-agent-sdk`, `redis`) = **835,5 MB** uncompressed (**hemat 1.122,5 MB = 57,4%**, ~**240–290 MB** NSIS LZMA2); `alembic.ini` hardcode `%(here)s/src/...`; `settings['llm']['providers']` kosong (provider pindah ke `ModelCatalogStore`). |
| **3** | Programmatic Alembic (foreign CWD), simulasi koersi SQLite→PG, `ModelCatalogStore`, live Uvicorn boot, `AIAgent_EA.ex5`, `test_env_example_parity.py` | Programmatic `alembic.command` lulus **3.269 ms** (**87/87 tabel**, 0 hilang); `ModelCatalogStore` memiliki **9 provider aktif**; `DrissionPage`/`hmmlearn`/`redis` = **0 import** di `src/monika/`, `playwright` = **167 hit**; `test_env_example_parity.py:233` hard-assert `DASHBOARD_API_KEYS`; **Uvicorn hang 59,4 dtk!** |
| **4** | Live non-blocking Uvicorn + traceback lifespan | **Bug produksi nyata (`G41`)**: `_dashboard_lifespan` (`api.py:137`) → `OnboardingService.warm_startup_caches()` → `AgentMemoryService.warm_cache()` query PostgreSQL **tanpa timeout** sebelum binding port `8000`! |
| **5** | Uvicorn + SQLite isolasi, Dual-Socket `[s1, s2]`, live WS `?ticket=`, Vite build ke scratch, Windows tools | Boot **1.105 ms**, WS `?ticket=` **210 ms**, graceful stop **161 ms**, `?api_key=` & evil origin ditolak; **Dual-Socket Uvicorn** lulus live; Vite build **4,14 MB** (`exit=0`) + temuan Google Fonts eksternal (`G42`); `winget v1.29`, `schtasks`, `whoami /groups` OK. |
| **6** | Paritas `BrokerAdapter` vs `MT5RemoteGatewayAdapter`, ECDSA P-256 + SHA-256 pin, QR URI budget, `POST /api/v1/kill` + `ESTOP`, baseline CI | `MT5RemoteGatewayAdapter` tidak override **8 metode `BrokerAdapter`** (`G43`); ECDSA P-256 + pin **258,5 ms** (`pin_match=True`, 0 dep); QR URI **185 byte** (Version ≤7); `ESTOP` terisolasi bersih di `MONIKA_HOME\ESTOP`; `design_tokens` (0 drift), `openapi` (100% sync), `arch+env` (25 passed), Rust `cargo test` (**124 passed in 0.01s**). |
| **7** | Profile cold vs warm `POST /api/v1/kill`, inspeksi 8 base method `BrokerAdapter`, URL eksternal frontend | `BrokerAdapter.is_connected()` default **`return True` (FAIL-OPEN!)**; `kill` warm = **483 ms** (cold 1st = 4.484 ms lazy import), `lifespan` SQLite = **575 ms**; URL eksternal frontend **hanya** Google Fonts. |
| **8** | 64-bit Win32 `CreateRestrictedToken`, `AIAgent_EA.mq5` comment/sidecar, `order_reconciler.py`, 45 root section `settings.example.yaml`, `oxlint` & Vitest | Win32 64-bit `CreateRestrictedToken(DISABLE_MAX_PRIVILEGE)=True (err=0)`; `AIAgent_EA.mq5` pakai sidecar file (comment bebas untuk 7-char `N:<4-hex>\|`); `order_reconciler.py:23` diam-diam mengadopsi posisi tak terlacak (`G46`); 45 root section terpetakan (`G45`); `oxlint` 0 error (96 ms); Vitest sampel 21/21 lulus. |
| **9** | Pydantic `TelegramConfig`, parity tests, tool scope `apps/`/`installer/`, Gate 3 & Gate 8 | **`TelegramConfig` menerapkan `extra='forbid'`** (`G48`); `ruff.exclude` butuh `apps/monika-native/src-tauri/{target,gen}` (`G49`); `lint-imports` **20/20 kept**; `doctor --offline` **exit 0**. |
| **10** | `test_settings_keys_audit.py` & `SchemaConfigEngine.test.tsx` | 3/3 backend & 5/5 frontend parity lulus; **0 anomali terbuka**. |

---

## 3. Katalog Lengkap 49 Gap Terverifikasi (`G1–G49`)

| Rentang | Kategori | Ringkasan Gap & Solusi Terkunci |
|---|---|---|
| **G1–G5** | Frontend & Remote Core | `G1` Dynamic `nodeRegistry.ts` base/WS URL (mengganti hardcoded `'/api/v1'` & `window.location.host` di 5 file); `G2` DPAPI & Android Keystore token storage; `G3` CORS & WS origin allowlist untuk `tauri://localhost`, `http/https://tauri.localhost`, `https://appassets.androidplatform.net`; `G4` `paired_devices` + QR OTP 120s + Device Token `mkd_*` tanpa role; `G5` Tailscale WireGuard/HTTPS + LAN ECDSA Pin + Cloudflare Named Tunnel menggantikan `ssh -L`. |
| **G6–G16** | Packaging, Onboarding, Hybrid & Mobile | `G6` Pemisahan `MONIKA_HOME` vs `Programs\Monika`; `G7` Relocatable Python 3.14 + lean wheels + `monika_core_rs.dll`; `G8` PG16 Portable + `pgvector` untuk Full; `G9` NSIS 1-layar nol pertanyaan teknis + uninstall jaga data; `G10` Redirect `/setup` + `/api/v1/onboarding/*` + Onboarding Hub + Spotlight Tour; `G11` 1-klik `ea_installer.py`; `G12` 3-Layer Anti-Double-Order; `G13` `MT5ExecutionGatewayServer`; `G14` Mobile-First 5-Tab Shell; `G15` Push $0 Local + Telegram + opsional CF Worker FCM; `G16` 1-klik `Upgrade Trial → Full` + Add-ons panel. |
| **G17–G30** | Codebase & Platform Landmines | `G17` Onboarding Standby Mode (`--allow-onboarding`); `G18` Lean Bundle hemat 1.122 MB (~240–290 MB NSIS LZMA2); `G19` CI-compiled Windows `pgvector` `vector.dll`; `G20` Windows VPS Session-1 Task Scheduler `/it` + AutoLogon untuk MT5 vs Service Session-0 untuk Headless; `G21` Rust `rustls` TLS/Pinning bridge atasi blokir WebView; `G22` 16 file kebocoran `REPO_ROOT`/`Path.cwd()`/relative path; `G23` Telegram Single-Poller Guard; `G24` Instant 4-channel WS disconnect saat Revoke; `G25` Zero-Leak Push $0; `G26` Split EA Heartbeat & Command Relay; `G27` Refactor `upgrade_trial_to_full()`; `G28` 100% V8 + 100% OpenAPI `response_model` + 0 `# pragma`; `G29` Auto Port-Fallback `8000..8099` & `5433..5499`; `G30` Zero-Login Local DPAPI Auto-Auth. |
| **G31–G40** | Red-Team FMEA Landmines | `G31` WebView2 `embedBootstrapper` + `VC_redist.x64.exe` pada Windows Server 2022; `G32` Win32 64-bit `CreateRestrictedToken` / `monika_pg` non-admin untuk PostgreSQL `initdb` di akun `Administrator` VPS; `G33` Auto-reconcile `models.yaml` (`ModelCatalogStore`) agar 1 Gemini key langsung hijau; `G34` Disarm `StartupWatchdog` saat Onboarding Standby; `G35` Seed idempoten 9 file `config/` + perbaikan `evidence_store.py`/`connors_rsi2_equity.py`; `G36` Atomic Node Switch (`AbortController` + reset `UNVERIFIED` + `X-Monika-Target-Node-Id` HTTP 409 + idle 0-node); `G37` 3-Layer Anti-Double-Order lintas DB terpisah; `G38` Tailscale zero-click `100.x.y.z` WireGuard + auto-upgrade `*.ts.net`; `G39` Pre-update graceful stop Engine & Postgres; `G40` NSIS `installerHooks`, `PID_FILE` cmdline guard, Postgres `max_wal_size=512MB`, Android `onResume` >5m biometric re-lock. |
| **G41–G49** | Temuan Empiris Live Iter 1–10 | `G41` Non-blocking `_dashboard_lifespan` + `asyncio.timeout(5.0)` (atasi hang 59 dtk); `G42` Bundel 3 font lokal (~350 KB `.woff2`, 100% offline & CSP `font-src 'self'`); `G43` Fail-closed `MT5RemoteGatewayAdapter.is_connected()` & implementasi 19 metode `BrokerAdapter`; `G44` Programmatic Alembic (`PACKAGE_ROOT/.../migrations`) + mesin koersi SQLite→PG (134 DateTime, 40 Bool, 12 JSON, 42 Numeric, 3 `TSVECTOR`, 74 `setval()`); `G45` Strict Portable-Sync ALLOWLIST (audit 45 root section); `G46` Prefix 7-char `N:<4-hex>\|` di MT5 order comment + Foreign-Node Guard di `OrderReconciler`; `G47` Global WebView interceptor (`<a target="_blank">`, `blob:` download, clipboard) + Private-Only LAN Firewall `8443`; `G48` Sinkronisasi 3-sisi `telegram.polling_enabled` (`TelegramConfig extra='forbid'` + `settings.example.yaml` + `settingsFieldCatalog.ts`); `G49` `.gitignore` & `ruff.exclude` untuk `apps/monika-native/src-tauri/{target,gen}`, Dual-Socket Uvicorn, & UTF-16 `origin.txt` MT5. |

---

## 4. Spesifikasi Kontrak Teknis & Blueprint Kode Eksak (Zero-Guesswork)

### 4.1 Kontrak Fase 0: Binary Single-Owner Auth (Pengganti 3-Role RBAC)

#### A. Batas Pemisahan Mutlak (HAPUS vs PERTAHANKAN)
- **HAPUS TOTAL**:
  - Backend simbol: `Role`, `ROLE_HIERARCHY`, `SafeModeManager`, `resolve_role`, `ENDPOINT_ROLES`, `require_role`, `require_role_dep`, `allow_safe_mode_override`, `downgrade_agent_chat_sessions_for_fingerprint`, `AuthRoleResponse`, `SafeModeRequest`, `ElevateRoleRequest`, WS event `safe_mode_changed`, file `src/monika/interfaces/dashboard/rbac.py`.
  - Env vars: `DASHBOARD_API_KEYS`, `DASHBOARD_ELEVATE_PIN`, `MONIKA_ALLOW_LOCALHOST_VIEWER`.
  - HTTP endpoints: `GET /api/v1/auth/role`, `POST /api/v1/auth/safe-mode`, `POST /api/v1/auth/elevate`.
  - Frontend state & UI: `userRole`, `authenticatedRole`, `safeMode`, `isAdmin`, `isOperator`, `isViewer`, `canMutate`, `elevateRole`, kartu Safe-Mode / Elevate PIN di `AppPreferencesTab.tsx`, dan seluruh gate `isReadOnly` berbasis RBAC.
- **PERTAHANKAN 100% UTUH (DO NOT TOUCH)**:
  1. `DASHBOARD_API_KEY` tunggal, `LocalAdminTokenManager` (cookie `HttpOnly; SameSite=Strict`), `DASHBOARD_ALLOWED_IPS`, `resolve_client_locality()`, `WsTicketManager` (hanya hapus field `role`; pertahankan `user_id`, `device_id`, `fingerprint`, single-use TTL 60s), CSRF (`Sec-Fetch-Site` + `Origin`), dan reject `?token=`/`?api_key=`.
  2. **Telegram Stranger Guard**: `_is_authorized`, `TELEGRAM_ADMIN_CHAT_ID`, `TELEGRAM_ALLOWED_USERS`.
  3. **AI Agent Self-Defense Fence**: `api_route_policy.py`, `ToolSafetyPolicy` (`tool_safety_policy.py`), HITL Approval, `RiskGate`, Paper Graduation Gate FR-5.3, serta flag internal `is_admin` pada `ChatAgent`/`memory_tool.py`/`monika_api_tool.py`/`_guardrail_evaluators.py` (selalu `True` untuk sesi Owner terautentikasi, `False` untuk subagent/untrusted).
  4. `owner_principal.py` & semua **LLM/Agent Task Roles** (`llm.task_roles`, `role_profiles.py`, `role_wall_clock.py`, `turn_budget.py`, `application/analysis/council/`, `prompt_evolution.py`, `agent_role`, `sender_role`, `target_role`, `chat_message.role`).

#### B. Signature Python Eksak Fase 0
```python
# src/monika/core/security/http_auth.py
@dataclass(frozen=True)
class OwnerAuthResult:
    authenticated: bool
    auth_mode: Literal["api_key", "device_token", "local_session", "none"]
    principal_id: str = "owner"
    device_id: Optional[str] = None
    fingerprint: str = ""

def verify_owner_credential(
    candidate_token: Optional[str],
    *,
    is_localhost: bool,
    configured_api_key: Optional[str],
    local_token_verifier: Optional[Callable[[str], bool]] = None,
    device_verifier: Optional[Callable[[str], Optional[str]]] = None,
) -> OwnerAuthResult:
    """Fail-closed binary owner auth: API key, mkd_* device token, or local boot token."""
```

```python
# src/monika/interfaces/dashboard/auth.py (replaces rbac.py)
from fastapi import HTTPException, Request

def require_owner_dep(request: Request) -> None:
    if getattr(request.state, "authenticated", False) is not True:
        raise HTTPException(status_code=401, detail="Owner authentication required")
```

```python
# src/monika/interfaces/dashboard/schemas/system.py
class AuthStatusResponse(ResponseSchema):
    authenticated: bool = Field(default=False)
    is_localhost: bool = Field(default=False)
    auth_required: bool = Field(default=True)
    auth_mode: Literal["api_key", "device_token", "local_session", "none"] = Field(default="none")

class LocalSessionResponse(ResponseSchema):
    status: str = Field(default="ok")
    mode: Literal["local_boot_token"] = Field(default="local_boot_token")
```

#### C. Inventaris File Eksak Terverifikasi Fase 0 (Hasil `git grep` Langsung)
- **Backend Core & Config (4 file)**:
  - `src/monika/core/security/http_auth.py`
  - `src/monika/core/config/protected_env_catalog.py`
  - `src/monika/core/config/security.py`
  - `.env.example`
- **Backend Dashboard Core & Schemas (5 file + 1 `[NEW]` + 1 `[DELETE]`)**:
  - `[NEW]` `src/monika/interfaces/dashboard/auth.py`
  - `[DELETE]` `src/monika/interfaces/dashboard/rbac.py`
  - `src/monika/interfaces/dashboard/api.py`
  - `src/monika/interfaces/dashboard/middleware.py`
  - `src/monika/interfaces/dashboard/schemas/__init__.py`
  - `src/monika/interfaces/dashboard/schemas/system.py`
- **Backend Dashboard Routes (31 file)**:
  - `src/monika/interfaces/dashboard/routes/{agents,backtest,benchmark,benchmark_actions,config,config_budget,config_models,credentials,custom_backtest,custom_indicators,intelligence,mcp_clients,mcp_server,memory,missions,observability,plugins,system,tokens,trace_search,uploads}.py` (21 file)
  - `src/monika/interfaces/dashboard/routes/trading_endpoints/{__init__,actions,analysis,market_data,orders,positions,risk}.py` (7 file)
  - `src/monika/interfaces/dashboard/routes/ws/{agent_chat,common,live_feed,logs,terminal_pty}.py` (5 file — catatan: total route+ws = 33 file, termasuk 5 WS)
- **Backend Gateway & Pairing (2 file)**:
  - `src/monika/interfaces/gateway/api_server.py`
  - `src/monika/application/services/pairing_service.py` (line 44: ubah `role: str = "operator"` → `"owner"`)
- **Backend Tests & Scripts (60 file test + 1 script)**:
  - Wajib cek eksplisit: `tests/conftest.py:285`, `tests/integration/interfaces/dashboard/conftest.py:17,24`, `tests/architecture/test_env_example_parity.py:233`, `tests/unit/interfaces/dashboard/test_fase6_settings_vault_and_safe_mode.py`, `tests/integration/interfaces/dashboard/test_dashboard_security_invariants.py`, `tests/unit/core/security/test_security_full_coverage.py`, `tests/unit/interfaces/telegram/test_cron_cli_rbac_and_telegram_lifecycle.py`, `scripts/simulate_websocket_handshake.py`.
- **Frontend Non-Test Files (39 file + 2 auto-generated OpenAPI)**:
  - Core/State: `frontend/src/store/dashboardStore.ts`, `frontend/src/lib/apiCore.ts`, `frontend/src/hooks/useWebSocket.ts`, `frontend/src/components/ui/OrderTicketForm.tsx`
  - Panels (top-level): `AgentChatPanel.tsx`, `AutonomousMissionsTab.tsx`, `MacroBriefPanel.tsx`, `PluginManagerPanel.tsx`, `SessionBrowserPanel.tsx`, `SettingsWorkspace.tsx`, `SubAgentsWorkspace.tsx`
  - Sub-panels: `brief_data/NewsFeedWorkspace.tsx`, `chat/ChatApprovalCard.tsx`, `config/{ConfigEditorMasthead,FieldControlRenderer,PaperConfigSection,SettingsConfigContext,SettingsSectionRenderer,StickySaveBar,StrategyProfileGovernanceCard,SymbolsConfigSection}.tsx`, `config/settingsConfigHook.ts`, `memory/AgentMemoriesAndCoreLayersView.tsx`, `observability/HarnessTelemetryCard.tsx`, `plugins/{MarketplaceAndPipViews,PluginConfigDrawer}.tsx`, `sessions/SessionTranscriptPane.tsx`, `settings/{AppPreferencesTab,BudgetSettingsTab,CredentialVaultTab,EngineDataSettingsTab,LlmSettingsTab,PluginsMcpSettingsTab,TradeRiskSettingsTab}.tsx`, `settings/llm/{DiscoveryBrowserModal,ModelCatalogSection,ProvidersManagerSection}.tsx`, `skills/SkillStudioTab.tsx`, `system/LiveLogsViewerCard.tsx`
  - Auto-generated: `frontend/src/types/openapi.json`, `frontend/src/types/openapi.ts`
- **Frontend Tests & E2E**:
  - 20 file unit test di `frontend/src/`
  - `frontend/e2e/start_e2e_server.py` (line 53: hapus `MONIKA_ALLOW_LOCALHOST_VIEWER`)
  - `frontend/e2e/dashboard_e2e.spec.ts` (lines 411, 440–447: ganti asersi Safe-Mode/Elevate ke Owner Auth status)
  - `frontend/e2e/missions_and_profiles.spec.ts` (lines 14–15, 163–164: mock `/api/v1/auth/status` alih-alih `/api/v1/auth/role`)

---

### 4.2 Skema Database ORM & Migrasi Alembic `0010_paired_devices_and_node_leases.py`

#### A. ORM Model (`src/monika/infrastructure/database/domain_models/remote_nodes.py`)
Mengikuti konvensi eksisting `custom_indicators.py` (`Base`, `_utcnow`, SQLAlchemy 2.0 `Mapped`/`mapped_column`), 100% kompatibel SQLite & PostgreSQL 16:
```python
from __future__ import annotations

from datetime import datetime
from typing import Any, Optional

from sqlalchemy import JSON, Boolean, DateTime, Index, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from monika.infrastructure.database.domain_models.base import Base, _utcnow


class PairedDevice(Base):
    """Paired owner device (Android/Windows/Linux) — Binary Single-Owner (no role column)."""
    __tablename__ = "paired_devices"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    device_name: Mapped[str] = mapped_column(String(120), nullable=False)
    platform: Mapped[str] = mapped_column(String(24), nullable=False)  # android|windows|linux
    token_salt: Mapped[str] = mapped_column(String(64), nullable=False)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    public_key_b64: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    push_token: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    last_ip: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    last_seen_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)
    revoked_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        Index("idx_paired_devices_token_hash", "token_hash", unique=True),
        Index("idx_paired_devices_revoked_at", "revoked_at"),
    )


class PairingChallenge(Base):
    __tablename__ = "pairing_challenges"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    otp_salt: Mapped[str] = mapped_column(String(64), nullable=False)
    otp_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    consumed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)

    __table_args__ = (Index("idx_pairing_challenges_expires", "expires_at"),)


class AccountExecutionLease(Base):
    __tablename__ = "account_execution_leases"

    account_key: Mapped[str] = mapped_column(String(160), primary_key=True)  # f"{server.lower()}:{login}"
    holder_node_id: Mapped[str] = mapped_column(String(64), nullable=False)
    holder_node_tag: Mapped[str] = mapped_column(String(8), nullable=False)  # 4-hex tag
    holder_label: Mapped[str] = mapped_column(String(120), nullable=False)
    holder_mode: Mapped[str] = mapped_column(String(16), nullable=False)     # local|vps
    acquired_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)
    heartbeat_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    __table_args__ = (Index("idx_account_leases_expires", "expires_at"),)


class OnboardingState(Base):
    __tablename__ = "onboarding_state"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default="singleton")
    installation_tier: Mapped[str] = mapped_column(String(16), nullable=False, default="trial")
    deployment_mode: Mapped[str] = mapped_column(String(24), nullable=False, default="local")
    steps_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    tour_completed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    completed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)
```
*(Wajib di-export di `src/monika/infrastructure/database/domain_models/__init__.py` & `models.py` agar `Base.metadata` mendaftarkan ke-4 tabel = total 91 tabel!)*

#### B. Blueprint Migrasi Alembic (`src/monika/infrastructure/database/migrations/versions/0010_paired_devices_and_node_leases.py`)
- `revision: str = "0010_paired_devices_and_node_leases"`
- `down_revision: Union[str, None] = "0009_widen_model_provider_columns"`
- Pola idempoten wajib:
  - Di `upgrade()`: cek `ctx = op.get_context()`; jika `not ctx.as_sql`, ambil `existing = set(sa.inspect(op.get_bind()).get_table_names())`. Buat tiap tabel + indexnya hanya bila belum ada.
  - Di `downgrade()`: hapus tabel dalam urutan terbalik (`onboarding_state`, `account_execution_leases`, `pairing_challenges`, `paired_devices`) hanya bila ada.

#### C. Domain Ports Murni (Patuh `.importlinter` Kontrak 2 & 6 — 0 SQLAlchemy, 0 I/O)
- `src/monika/domain/ports/device_pairing_port.py`: Protocol `DevicePairingStorePort` (`create_challenge`, `consume_challenge`, `create_device`, `find_active_device_by_hash`, `list_devices`, `revoke_device`, `update_push_token`, `touch_device_seen`, `get_onboarding_state`, `upsert_onboarding_state`).
- `src/monika/domain/ports/node_lease_port.py`: Protocol `AccountLeasePort` (`acquire_lease`, `renew_lease`, `release_lease`, `inspect_lease`).

---

### 4.3 Kontrak Token Perangkat, QR Pairing (185B), Header Node (409) & MT5 `N:<4-hex>|` Guard

1. **Device Token (`src/monika/core/security/device_tokens.py`)**:
   - Format: `mkd_` + `secrets.token_urlsafe(32)` (~47 char).
   - Header HTTP: `X-Device-Token: mkd_...` atau `Authorization: Bearer mkd_...`.
   - Verifikasi: `hashlib.sha256(f"{salt}:{candidate}".encode()).hexdigest()` + `hmac.compare_digest` + tolak fail-closed jika `revoked_at is not None`.
   - Revoke 4-kanal WS (`G24`): `DELETE /api/v1/remote/devices/{device_id}` mengisi `revoked_at = datetime.now(UTC)` lalu memanggil `await close_all_ws_for_device(device_id, code=1008)` pada registry WS untuk `live_feed`, `agent_chat`, `logs`, dan `terminal_pty` (`<100 ms`).
2. **Compact QR Pairing URI (`<= 200 bytes`, QR Version `<= 7`)**:
   ```text
   monika://pair?v=1&id=<node_id>&n=<label>&e=<url1>,<url2>&p=<43char_b64url_sha256_pin>&o=<XXXX-XXXX>
   ```
   - `id`: `nd_<12hex>` (persisten di `MONIKA_HOME/data/node_identity.json`)
   - `n`: nama ramah (maks 24 char)
   - `e`: daftar endpoint terurut prioritas (mis. `https://vps-sg.tailnet.ts.net,https://192.168.1.50:8443` atau `http://100.x.y.z:8000` di atas WireGuard)
   - `p`: 43-char Base64URL tanpa padding dari `SHA-256(DER(node.crt))`
   - `o`: OTP 8-karakter (`XXXX-XXXX`, alfabet `23456789ABCDEFGHJKLMNPQRSTUVWXYZ`), single-use TTL 120s, maks 3 percobaan, lockout 5 menit per IP.
3. **Target-Node Mutation Guard (`G36`)**:
   - Setiap mutasi `POST`/`PUT`/`PATCH`/`DELETE` ke `/api/v1/*` (kecuali `/api/v1/remote/pair/exchange` & `/api/v1/auth/*`) membawa `X-Monika-Target-Node-Id: <active_node_id>`.
   - Middleware memeriksa kecocokan dengan `node_identity.node_id`; jika tidak cocok → langsung kembalikan **`HTTP 409 Conflict`** fail-closed!
4. **3-Layer Anti-Double-Order + MT5 Comment `N:<4-hex>|` (`G37`, `G46`)**:
   - **Layer 1 (Shared DB Lease)**: `account_execution_leases` dengan `account_key = f"{server.lower()}:{login}"`, TTL 90s, heartbeat 30s.
   - **Layer 2 (Peer-to-Peer HTTP Probe)**: Sebelum mengaktifkan eksekusi Live saat PC Lokal & VPS punya DB terpisah, node mem-ping peer terdaftar di `GET /api/v1/remote/node/execution-lease`; jika peer memegang akun sama → tolak fail-closed (tetap Standby/Paper).
   - **Layer 3 (MT5 Comment Foreign-Node Guard)**:
     - Format order comment: `f"N:{node_tag}|{base_comment}"[:31]` (aman terhadap limit 31 char MT5 dan 100% aman terhadap `AIAgent_EA.mq5` yang menggunakan file sidecar untuk emergency SL).
     - Di `src/monika/application/scheduler/order_reconciler.py`: saat mendeteksi posisi/order dengan `magic == AI_MAGIC_NUMBER` dan comment berawalan `N:<other_tag>|` dengan `<other_tag> != self.node_tag` → **JANGAN diadopsi**; langsung trigger fail-closed halt (`FOREIGN_NODE_DETECTED`), tulis activity log, dan kirim alert kritis ke Owner. Trade manual (`magic == 0`) & recovery node sendiri (`N:<my_tag>|` atau legacy tanpa `N:`) tetap aman tanpa false-positive.

---

### 4.4 Kontrak REST API, Pydantic Schemas, Trial→Full Engine & 19-Metode Split Gateway

#### A. Pydantic Schemas Baru (100% `ResponseSchema` / `BaseSchema` — Patuh `generate_openapi_types.py --check --check-coverage`)
- `src/monika/interfaces/dashboard/schemas/onboarding.py`:
  - `Mt5TerminalCandidate(ResponseSchema)`: `data_dir: str`, `install_dir: str`, `terminal_exe: str`, `experts_dir: str`, `ea_installed: bool`, `ea_sha256_match: bool`
  - `OnboardingStatusResponse(ResponseSchema)`: `standby_mode: bool`, `ai_ready: bool`, `active_providers: List[str]`, `mt5_terminals: List[Mt5TerminalCandidate]`, `mt5_connected: bool`, `algo_trading_enabled: bool`, `ea_installed: bool`, `ea_heartbeat_alive: bool`, `ea_magic_match: bool`, `paired_devices_count: int`, `telegram_ready: bool`, `trader_profile_ready: bool`, `installation_tier: Literal["trial", "full"]`, `deployment_mode: Literal["local", "vps", "remote_only"]`, `paper_trading_enabled: bool`, `tour_completed: bool`
  - `ProbeLlmRequest(BaseSchema)`: `provider: str`, `api_key: str`, `model: Optional[str] = None`, `save: bool = True`
  - `ProbeResultResponse(ResponseSchema)`: `ok: bool`, `latency_ms: float`, `message: str`, `reconciled_disabled_providers: List[str] = Field(default_factory=list)`
  - `ProbeMt5Request(BaseSchema)`: `login: int`, `password: str`, `server: str`, `terminal_exe: Optional[str] = None`, `save: bool = True`, `auto_install_ea: bool = True`
  - `Mt5ProbeResponse(ResponseSchema)`: `ok: bool`, `account_name: Optional[str] = None`, `balance: Optional[float] = None`, `currency: Optional[str] = None`, `algo_trading_enabled: bool = False`, `ea_installed: bool = False`, `message: str = ""`
  - `InstallEaRequest(BaseSchema)`: `terminal_data_dir: str`, `magic_number: Optional[int] = None`
  - `EaInstallResponse(ResponseSchema)`: `installed: bool`, `target_path: str`, `sha256: str`, `ea_heartbeat_alive: bool`, `ea_magic_match: bool`, `message: str`
  - `ProbeTelegramRequest(BaseSchema)`: `bot_token: str`, `admin_chat_id: str`, `save: bool = True`
  - `TraderProfileRequest(BaseSchema)`: `risk_preset: Literal["conservative", "balanced", "growth"]`, `risk_per_trade_pct: float`, `trading_style: str`, `notes: str = ""`
  - `CompleteOnboardingRequest(BaseSchema)`: `mark_tour_completed: bool = False`, `promote_engine: bool = True`
  - `OnboardingCompleteResponse(ResponseSchema)`: `promoted: bool`, `standby_mode: bool`, `startup_warnings: List[str] = Field(default_factory=list)`
  - `UpgradeTierRequest(BaseSchema)`: `target_database_url: Optional[str] = None`, `dry_run: bool = False`
  - `UpgradeTierResponse(ResponseSchema)`: `upgraded: bool`, `backup_path: str`, `backup_sha256: str`, `tables_migrated: int`, `rows_migrated: int`, `sequences_reset: int`, `tsvectors_recomputed: int`, `warnings: List[str] = Field(default_factory=list)`
- `src/monika/interfaces/dashboard/schemas/remote_devices.py`:
  - `NodeIdentityResponse(ResponseSchema)`: `node_id: str`, `node_tag: str`, `label: str`, `deployment_mode: Literal["local", "vps", "remote_only"]`, `installation_tier: Literal["trial", "full"]`, `os_name: str`, `app_version: str`, `standby_mode: bool`, `paper_trading_enabled: bool`
  - `ExecutionLeaseStatusResponse(ResponseSchema)`: `account_key: Optional[str]`, `holding_live_lease: bool`, `holder_node_id: Optional[str]`, `holder_node_tag: Optional[str]`, `expires_at: Optional[str]`
  - `PairChallengeResponse(ResponseSchema)`: `challenge_id: str`, `otp_code: str`, `qr_uri: str`, `expires_at: str`, `endpoints: List[str]`, `cert_pin_sha256: str`
  - `PairExchangeRequest(BaseSchema)`: `otp_code: str`, `device_name: str`, `platform: Literal["android", "windows", "linux"]`, `public_key_b64: Optional[str] = None`
  - `PairExchangeResponse(ResponseSchema)`: `device_id: str`, `device_token: str`, `node_identity: NodeIdentityResponse`
  - `PairedDeviceItem(ResponseSchema)`: `id: str`, `device_name: str`, `platform: str`, `last_seen_at: Optional[str]`, `last_ip: Optional[str]`, `active_ws_count: int`, `created_at: str`
  - `PairedDevicesListResponse(ResponseSchema)`: `devices: List[PairedDeviceItem]`
  - `PushTokenRequest(BaseSchema)`: `push_token: str`
  - `TunnelStatusResponse(ResponseSchema)`: `lan_enabled: bool`, `lan_url: Optional[str]`, `lan_cert_pin: Optional[str]`, `lan_network_profile: Literal["private", "public", "unknown"]`, `tailscale_installed: bool`, `tailscale_connected: bool`, `tailscale_ip: Optional[str]`, `tailscale_https_url: Optional[str]`, `cloudflare_enabled: bool`, `cloudflare_url: Optional[str]`
  - `TunnelConfigureRequest(BaseSchema)`: `enable_lan_tls: Optional[bool] = None`, `enable_tailscale_serve: Optional[bool] = None`, `cloudflare_tunnel_token: Optional[str] = None`
  - `ConfigSyncBundleResponse(ResponseSchema)`: `source_node_id: str`, `source_label: str`, `exported_at: str`, `settings_patch: Dict[str, Any]`, `markdown_files: Dict[str, str]`
  - `ApplyConfigSyncRequest(BaseSchema)`: `bundle: ConfigSyncBundleResponse`, `dry_run: bool = True`
  - `ApplyConfigSyncResponse(ResponseSchema)`: `applied: bool`, `dry_run: bool`, `changed_keys: List[str]`, `rejected_keys: List[str]`, `backup_path: Optional[str] = None`

#### B. 20 Endpoint REST Baru
- **Onboarding (`src/monika/interfaces/dashboard/routes/onboarding.py`)** — semua dilindungi `Depends(require_owner_dep)`:
  1. `GET /api/v1/onboarding/status` → `OnboardingStatusResponse`
  2. `POST /api/v1/onboarding/probe-llm` → `ProbeResultResponse` *(+ auto-reconcile `models.yaml` via `ModelCatalogStore` — `G33`)*
  3. `GET /api/v1/onboarding/mt5-terminals` → `Mt5TerminalsResponse`
  4. `POST /api/v1/onboarding/probe-mt5` → `Mt5ProbeResponse`
  5. `POST /api/v1/onboarding/install-ea` → `EaInstallResponse`
  6. `POST /api/v1/onboarding/probe-telegram` → `ProbeResultResponse`
  7. `POST /api/v1/onboarding/trader-profile` → `ActionStatusResponse`
  8. `POST /api/v1/onboarding/complete` → `OnboardingCompleteResponse`
  9. `POST /api/v1/onboarding/upgrade-tier` → `UpgradeTierResponse`
- **Remote & Hybrid (`src/monika/interfaces/dashboard/routes/remote_devices.py`)**:
  10. `GET /api/v1/remote/node/identity` (Owner) → `NodeIdentityResponse`
  11. `GET /api/v1/remote/node/execution-lease` (Owner) → `ExecutionLeaseStatusResponse`
  12. `POST /api/v1/remote/pair/challenge` (Owner) → `PairChallengeResponse`
  13. `POST /api/v1/remote/pair/exchange` (**Public + OTP + 3 tries / 5m IP lockout**) → `PairExchangeResponse`
  14. `GET /api/v1/remote/devices` (Owner) → `PairedDevicesListResponse`
  15. `DELETE /api/v1/remote/devices/{device_id}` (Owner) → `ActionStatusResponse` *(+ 4-channel WS revoke `<100 ms`)*
  16. `POST /api/v1/remote/devices/push-token` (Owner) → `ActionStatusResponse`
  17. `GET /api/v1/remote/tunnel/status` (Owner) → `TunnelStatusResponse`
  18. `POST /api/v1/remote/tunnel/configure` (Owner) → `TunnelStatusResponse`
  19. `POST /api/v1/remote/config/export-sync` (Owner) → `ConfigSyncBundleResponse`
  20. `POST /api/v1/remote/config/apply-sync` (Owner) → `ApplyConfigSyncResponse`

#### C. Hybrid Config Sync ALLOWLIST vs DENYLIST (`G45`)
- **ALLOWLIST (Hanya key ini yang boleh di-export & di-apply)**:
  - `trading.asset_universe`, `trading.restricted_assets`, `trading.strategy_profile`, `trading.decision_mode`, `trading.risk` *(tetap tervalidasi batas keras `RiskGate`)*, `trading.edge_strategy`, `trading.indicators`, `trading.schedule`, `trading.position_guardian`, `trading.weekend_management`, `trading.position_review`, `llm.task_roles`, `llm.cycle_budget`, `llm.decision_ensemble`, `config/TRADING_SOUL.md`, `config/MACRO_REALITY.md`.
- **DENYLIST MUTLAK (Ditolak jika masuk payload; dicatat di `rejected_keys`)**:
  - `installation_tier`, `environment`, `database`, `paper_trading.enabled`, `execution`, `telegram`, `security`, `observability`, `.env` secrets, `node_identity.json`.

#### D. Algoritma Deterministik `upgrade_trial_to_full()` (`G27`, `G44`)
1. Kunci engine (pause cycle) + buat backup SQLite atomik (`MONIKA_HOME/backups/monika_pre_upgrade_<ts>.db`) + simpan SHA-256.
2. Jalankan programmatic Alembic (`alembic.command.upgrade(cfg, "head")`, `script_location = get_alembic_migrations_dir()`) terhadap target PostgreSQL 16 + `CREATE EXTENSION IF NOT EXISTS vector;`.
3. Urutkan seluruh tabel `Base.metadata.sorted_tables` (topological FK order — 87 tabel eksisting + 4 tabel `0010` = 91 tabel).
4. Untuk tiap tabel: baca batch 500 row dari SQLite; koersi kolom `DateTime` (ISO string → timezone-aware UTC `datetime`, 134 kol), `Boolean` (`0/1` → `bool`, 40 kol), `JSON` (string → `dict/list`, 12 kol), `Numeric` (string/float → `Decimal(str(x))`, 42 kol); **skip** 3 kolom `TSVECTOR` (`market_chronicle`, `trading_state_logs`, `decision_reflections`).
5. Recompute 3 kolom `TSVECTOR` di PostgreSQL via `UPDATE <table> SET <tsvec_col> = to_tsvector('english', coalesce(<text_col>, ''))`.
6. Reset seluruh 74+ integer PK sequence via `SELECT setval(pg_get_serial_sequence('<table>', '<pk>'), COALESCE(MAX(<pk>), 1), MAX(<pk>) IS NOT NULL) FROM <table>`.
7. Verifikasi `COUNT(*)` setiap tabel SQLite == PostgreSQL; jika cocok 100%, tulis `.monika_tier = full` + perbarui `DATABASE_URL` secara atomik. Jika gagal pada tahap mana pun → rollback target & biarkan Trial SQLite 100% utuh!

#### E. Paritas 19-Metode `BrokerAdapter` & `MT5ExecutionGatewayServer` (`G13`, `G26`, `G43`)
Verifikasi langsung terhadap `src/monika/infrastructure/brokers/broker_adapter.py` vs `mt5_remote_gateway_adapter.py`:
- **11 Metode Sudah Ada di `MT5RemoteGatewayAdapter`**: `ensure_connected`, `get_tick`, `get_current_price`, `submit_order`, `cancel_order`, `close_position`, `get_orders`, `get_positions`, `get_open_positions`, `get_account_info`, `get_deal_history`.
- **8 Metode WAJIB Ditambahkan di S4-A (`MT5RemoteGatewayAdapter` + `mt5_gateway_server.py`)**:
  1. `is_connected() -> bool` — **WAJIB override fail-closed `return bool(self._connected)`** (base class mengembalikan `True` fail-open!).
  2. `get_spread(symbol)` → `GET /spread/{symbol}`
  3. `get_quote(symbol)` → `GET /quote/{symbol}`
  4. `get_bars(symbol, timeframe, count, ...)` → `GET /bars/{symbol}`
  5. `get_order_book(symbol)` → `GET /order-book/{symbol}`
  6. `modify_pending_order(ticket, price, sl, tp, ...)` → `PATCH /orders/{ticket}`
  7. `close_all_positions(comment="KillSwitch")` → `POST /positions/close-all`
  8. `get_order_history(days=...)` → `GET /order-history`
- **EA Watchdog Relay di `mt5_gateway_server.py`**:
  - `POST /ea/heartbeat` → menulis `ai_agent_heartbeat.txt` lokal; jika VPS putus >240s, file basi dan `AIAgent_EA.ex5` menutup posisi secara fail-closed.
  - `GET /ea/status` → membaca `ea_heartbeat.txt` + `magic=<int>`.
  - `POST /ea/command` → meneruskan perintah darurat ke EA bridge lokal.
  - Auth: wajib `Authorization: Bearer <MT5_GATEWAY_TOKEN>` (fail-closed saat boot bila kosong); bind hanya `127.0.0.1:8080` (+ Tailscale IP `100.x.y.z` jika ada, ZERO `0.0.0.0`).

---

### 4.5 Kontrak Frontend (`nativeBridge.ts`, `nodeRegistry.ts`, Local Fonts & Mobile 5-Tab Shell)

#### A. Bundled Local Fonts (`G42`)
- Hapus Google Fonts `<link>` dari `frontend/index.html:8-11`.
- Impor `@fontsource/plus-jakarta-sans/{400,500,600,700}.css`, `@fontsource/jetbrains-mono/{400,500,600}.css`, `@fontsource/instrument-serif/400.css` di `frontend/src/main.tsx`.

#### B. Blueprint `frontend/src/lib/nativeBridge.ts` (DI-Testable 100% V8)
```ts
export type NativePlatform = 'web' | 'tauri-windows' | 'tauri-android';

export interface LocalEngineBootstrap {
  baseUrl: string;
  localApiKey: string;
  nodeId: string;
}

export interface NativeBridgeAdapter {
  getPlatform(): NativePlatform;
  secureStoreGet(key: string): Promise<string | null>;
  secureStoreSet(key: string, value: string): Promise<void>;
  secureStoreDelete(key: string): Promise<void>;
  getLocalEngineBootstrap(): Promise<LocalEngineBootstrap | null>;
  pinnedFetch(url: string, init: RequestInit & { certPinSha256?: string }): Promise<Response>;
  openExternalUrl(url: string): Promise<void>;
  saveOrShareFile(filename: string, mimeType: string, data: Uint8Array | string): Promise<void>;
  copyToClipboard(text: string): Promise<void>;
  scanQrCode(): Promise<string | null>;
  authenticateBiometric(reason: string): Promise<boolean>;
  checkForUpdate(): Promise<{ available: boolean; version?: string }>;
}

export function createNativeBridge(adapter?: NativeBridgeAdapter): NativeBridgeAdapter;
export function installGlobalWebViewInterceptors(bridge: NativeBridgeAdapter): () => void; // intercepts <a target="_blank">
```

#### C. Blueprint `frontend/src/lib/nodeRegistry.ts` & Atomic Node Switch (`G1`, `G36`)
```ts
export interface NodeProfile {
  nodeId: string;          // "nd_<12hex>"
  label: string;           // "PC Rumah" | "VPS Singapura"
  mode: 'local' | 'vps';
  endpoints: string[];     // ordered priority: Tailscale HTTPS -> WireGuard -> LAN TLS
  certPinSha256?: string;  // 43-char Base64URL SHA-256 pin
  authKind: 'local_dpapi' | 'device_token' | 'api_key';
  lastHealthyEndpoint?: string;
}
```
- **5 File Wajib Migrasi ke `nodeRegistry.getActiveBaseUrl()` / `getActiveWsUrl()`**:
  1. `frontend/src/lib/apiClient.ts`
  2. `frontend/src/hooks/useWebSocket.ts`
  3. `frontend/src/hooks/useAgentChatWs.ts`
  4. `frontend/src/components/panels/TerminalPanel.tsx`
  5. `frontend/src/components/panels/system/LiveLogsViewerCard.tsx`
- **Atomic Node Switch (`switchActiveNode(nodeId)`)**:
  1. Abort shared `AbortController` dan buat instance baru.
  2. Dispatch `window.dispatchEvent(new CustomEvent('monika:node-changed', { detail: { nodeId } }))` → semua hook WS menutup socket lama & reset `lastSeq = 0`.
  3. Panggil `useDashboardStore.getState().resetForNodeSwitch()` → set `overview`, `positions`, `orders`, `risk`, `activity`, `health`, `brief` ke `null` (`UNVERIFIED`).
  4. Semua mutasi menyertakan header `X-Monika-Target-Node-Id: <activeNodeId>`.
  5. Jika `nodes.length === 0` (Android pertama dibuka): `usePolling` & `useWebSocket` tetap **idle total** (0 network error), `App.tsx` langsung render `QrPairingWelcome`.

#### D. Copywriting Minimalis Bilingual (`ID` / `EN`, Aturan 1-1-1)
- **Installer 1-Layar**: `Pasang Monika` | `Pilih paket. Semua komponen dipasang otomatis.` | Kartu `Trial — Coba aman (Paper Trading + SQLite)` vs `Full — Siap 24/7 (PostgreSQL + VPS + Live)` | Mode: `PC Lokal` / `Server VPS 24/7` / `Remote Saja (~15 MB)` | Tombol `Pasang Sekarang`.
- **Onboarding Hub (4 Langkah)**:
  1. `Kunci AI`: *"Masukkan 1 API Key Gemini agar Monika bisa menganalisis pasar."* → `[ Buka Google AI Studio ↗ ]` + `[ Tes & Simpan ]`
  2. `MetaTrader 5`: *"Hubungkan akun MT5 untuk data pasar & eksekusi."* → Auto-deteksi UTF-16 `origin.txt` + `[ Tes & Pasang EA Watchdog ]` (live poll 2s) / `[ Lanjut Mode Simulasi ]`
  3. `HP Android & VPS`: *"Scan QR dari HP Android atau sambungkan VPS 24/7."* → QR 185B + `[ Hubungkan ke VPS ]`
  4. `Profil & Tools`: *"Pilih batas risiko Anda. Tools tambahan bisa diisi nanti."* → 3 kartu risiko + Telegram + Add-ons
- **Android 5 Bottom Tabs**: `Cockpit` | `Positions` (+ Biometric HITL Approval) | `Chat AI` | `Risk` | `Control` (`Slide-to-Kill` merah kontras tinggi + `onResume` >5 menit Biometric Re-Lock; Web PTY disembunyikan di Android).

---

### 4.6 Blueprint Tauri v2, Rust Supervisors, NSIS Installer, VPS & CI Release

#### A. `apps/monika-native/src-tauri/tauri.conf.json` (Bagian Kunci)
```json
{
  "productName": "Monika",
  "identifier": "ai.monika.trading",
  "build": {
    "frontendDist": "../../../frontend/dist",
    "devUrl": "http://127.0.0.1:5173"
  },
  "app": {
    "security": {
      "csp": "default-src 'self'; font-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; connect-src 'self' http://127.0.0.1:* ws://127.0.0.1:* https://*.ts.net wss://*.ts.net https: wss:"
    }
  },
  "bundle": {
    "targets": ["nsis"],
    "windows": {
      "webviewInstallMode": { "type": "embedBootstrapper" },
      "nsis": {
        "installMode": "currentUser",
        "installerHooks": "./nsis/hooks.nsh"
      }
    }
  },
  "plugins": {
    "updater": {
      "endpoints": ["https://github.com/<owner>/<repo>/releases/latest/download/latest.json"]
    }
  }
}
```

#### B. `apps/monika-native/src-tauri/Cargo.toml` Crate Matrix (`+crt-static` pada release Windows)
- **Shared**: `tauri = "2"`, `tauri-plugin-notification`, `tauri-plugin-store`, `tauri-plugin-http`, `tauri-plugin-websocket`, `tauri-plugin-opener`, `tauri-plugin-dialog`, `tauri-plugin-fs`, `tauri-plugin-clipboard-manager`, `tauri-plugin-os`, `serde`, `serde_json`, `tokio`, `reqwest` (`rustls-tls`), `rustls`, `sha2`, `base64`.
- **`[target.'cfg(not(any(target_os = "android", target_os = "ios")))'.dependencies]`**: `tauri-plugin-shell`, `tauri-plugin-updater`, `tauri-plugin-single-instance`, `keyring`, `mdns-sd`, `windows-sys` (`Win32_Security`, `Win32_System_Threading`, `Win32_Foundation`).
- **`[target.'cfg(any(target_os = "android", target_os = "ios"))'.dependencies]`**: `tauri-plugin-biometric`, `tauri-plugin-barcode-scanner`.

#### C. Rust Supervisors & Windows VPS Internals (`G20`, `G29`, `G32`, `G39`, `G40`, `G47`)
1. **`engine_supervisor.rs`**: scan port kosong `8000..8099`; spawn `runtime/python/python.exe -m monika.interfaces.cli.main run --allow-onboarding --port <p>` dengan `MONIKA_HOME=%LOCALAPPDATA%\Monika`; poll `/api/v1/ping` (90s first-boot timeout); restart eksponensial (maks 5x/5m); sebelum quit atau auto-update, panggil `/api/v1/actions/shutdown` + tunggu max 10s (`G39`).
2. **`postgres_supervisor.rs`**: scan port kosong `5433..5499`; jika proses berjalan dengan elevated token `Administrator` (VPS Windows Server), spawn `initdb.exe` / `pg_ctl.exe` dengan Win32 64-bit `OpenProcessToken` + `CreateRestrictedToken(DISABLE_MAX_PRIVILEGE)` + `CreateProcessAsUserW` (fallback akun lokal non-admin `monika_pg` — `G32`); tulis `postgresql.conf` (`listen_addresses='127.0.0.1'`, `max_wal_size='512MB'`, `log_rotation_age='1d'`, `log_truncate_on_rotation=on` — `G40`); jalankan `CREATE EXTENSION IF NOT EXISTS vector;`; hentikan lewat `pg_ctl stop -m fast` sebelum quit/update.
3. **`vps_autostart.rs`**: Windows VPS + MT5 → Task Scheduler `/sc onlogon /delay 0000:10 /it` (Session 1 interaktif, bukan Session 0 SYSTEM) + helper Sysinternals AutoLogon (`G20`); Windows VPS Headless → Windows Service; LAN TLS `8443` → aturan Windows Firewall **Private-Profile-Only** (`netsh advfirewall firewall add rule ... profile=private` — `G47`).
4. **`nsis/hooks.nsh`**: 1 layar kustom (`Trial`/`Full` + `PC Lokal`/`VPS 24/7`/`Remote Saja`); tulis `%LOCALAPPDATA%\Monika\.monika_tier` & `.monika_mode`; jalankan `VC_redist.x64.exe /install /quiet /norestart` jika `vcruntime140_1.dll` hilang (`G31`); pada **Uninstall**, HANYA hapus folder program & biarkan `%LOCALAPPDATA%\Monika\` 100% utuh kecuali user mencentang eksplisit *"Hapus semua data & riwayat trading"* (default tidak tercentang).

#### D. `.github/workflows/release-native.yml` ($0 Pipeline)
- **Job 1 (`windows-latest`)**: Compile `monika_core_rs.dll` (`cargo build --release`), compile MSVC `pgvector` `vector.dll` terhadap headers PostgreSQL 16 (`G19`), jalankan `installer/windows/build_runtime_bundle.py`, build `Monika-Setup.exe` & `Monika-Remote-Setup.exe` (`cargo tauri build`), opsional SignPath OSS signing (`if: github.event.repository.private == false`).
- **Job 2 (`ubuntu-latest`)**: JDK 17 + Android SDK/NDK, `cargo tauri android build` → `Monika-Remote.apk` & `.aab`.
- **Job 3 (`release`)**: Publish aset + SHA-256 checksums + Tauri updater `latest.json` ke GitHub Releases.

---

## 5. Daftar Persetujuan Eksplisit Pemilik Sebelum Eksekusi (`AGENTS.md §2 & §5.8`)

Sebelum sesi eksekusi terkait dimulai, pemilik wajib menyetujui 2 item berikut:
1. **§5.1 — Persetujuan Test Fase 0 (`AGENTS.md §2`)**: Penghapusan/migrasi test case khusus 3-role RBAC (`VIEWER`/`OPERATOR`/`ADMIN`) & `SafeModeManager` (termasuk `test_env_example_parity.py:233`, `test_fase6_settings_vault_and_safe_mode.py`, `dashboard_e2e.spec.ts:411,440-447`, `missions_and_profiles.spec.ts:14,163`) sambil mempertahankan 100% test AuthN, CSRF, IP allowlist, WS ticket, Kill-Switch, Telegram Stranger Guard, HITL, & `RiskGate`.
2. **§5.2 — Persetujuan Dependensi Baru $0 (`AGENTS.md §5.8`)**:
   - **Python (`pyproject.toml` & `requirements.txt`)**: **0 dependency wajib baru!** Pindahkan `llmlingua` & `claude-agent-sdk` ke optional extras; keluarkan `redis`, `DrissionPage`, `hmmlearn` (0 import di `src/monika/`) dari lean bundle (~835,5 MB uncompressed → ~240–290 MB NSIS LZMA2).
   - **Frontend (`frontend/package.json`)**: `qrcode`, `@fontsource/plus-jakarta-sans`, `@fontsource/jetbrains-mono`, `@fontsource/instrument-serif`, `@tauri-apps/api`, `@tauri-apps/plugin-{notification,store,http,websocket,opener,dialog,fs,clipboard-manager,os,shell,updater,biometric,barcode-scanner}` (seluruhnya MIT).
   - **Rust (`apps/monika-native/src-tauri/Cargo.toml`)**: daftar crate MIT/Apache-2.0 di §4.6B.
   - **Installer & CI**: Astral `python-build-standalone` 3.14, PostgreSQL 16 EDB Portable + CI MSVC `pgvector`, Microsoft `VC_redist.x64.exe` + WebView2 Bootstrapper, opsional `cloudflared`, NSIS, JDK 17 + Android SDK/NDK — seluruhnya **$0**.

---

## 6. Playbook Eksekusi Rinci Per Sesi (`S0-A` s/d `S6-A`)

### Sesi S0-A — Fase 0 Backend: Cabut 3-Role RBAC & `SafeModeManager`
- **Prasyarat**: Persetujuan pemilik §5.1.
- **File Target**:
  - `[NEW]` `src/monika/interfaces/dashboard/auth.py`
  - `[DELETE]` `src/monika/interfaces/dashboard/rbac.py`
  - `[MODIFY]` `src/monika/core/security/http_auth.py`, `src/monika/core/config/{protected_env_catalog,security}.py`, `.env.example`, `src/monika/interfaces/dashboard/{api,middleware}.py`, `src/monika/interfaces/dashboard/schemas/{__init__,system}.py`, 31 route files + 5 WS files (§4.1C), `src/monika/interfaces/gateway/api_server.py`, `src/monika/application/services/pairing_service.py`
  - `[MODIFY]` `tests/conftest.py:285`, `tests/integration/interfaces/dashboard/conftest.py:17,24`, `tests/architecture/test_env_example_parity.py:233`, & 57 backend test files RBAC (§4.1C)
- **Aturan Kritis**: Pertahankan 100% `LocalAdminTokenManager`, CSRF, IP allowlist, `WsTicketManager` (tanpa `role`), Telegram Stranger Guard, & AI Self-Defense Fence (`is_admin=True` untuk sesi Owner).
- **Perintah Verifikasi (PowerShell 5.1, sekuensial)**:
  ```powershell
  venv\Scripts\python.exe -m ruff check .
  venv\Scripts\python.exe -m lint_imports
  $env:NODE_OPTIONS='--max-old-space-size=4096'; npx pyright
  venv\Scripts\python.exe -m coverage run --branch --source=src/monika -m pytest tests/unit/core/security/ tests/unit/interfaces/dashboard/ tests/integration/interfaces/dashboard/ tests/architecture/test_env_example_parity.py tests/architecture/test_layer_contracts.py -n 0 -q
  venv\Scripts\python.exe -m coverage report --include="*http_auth.py,*auth.py,*middleware.py,*routes/system.py" --show-missing --fail-under=100
  Remove-Item .coverage* -ErrorAction SilentlyContinue
  venv\Scripts\python.exe -m pytest tests -q -n 2 --dist worksteal -m "not live and not network"
  venv\Scripts\python.exe -m monika.interfaces.cli.main doctor --offline
  ```
- **Commit**: `refactor(auth): replace 3-role dashboard RBAC with single-owner auth`

### Sesi S0-B — Fase 0 Frontend: Bersihkan RBAC & Safe-Mode UI
- **Prasyarat**: `S0-A` `[x]`.
- **File Target**:
  - `[REGEN]` `frontend/src/types/openapi.json`, `frontend/src/types/openapi.ts`
  - `[MODIFY]` 39 file non-test frontend (§4.1C), 20 unit test frontend, `frontend/e2e/start_e2e_server.py`, `frontend/e2e/dashboard_e2e.spec.ts`, `frontend/e2e/missions_and_profiles.spec.ts`
- **Perintah Verifikasi**:
  ```powershell
  venv\Scripts\python.exe scripts/generate_openapi_types.py
  venv\Scripts\python.exe scripts/generate_openapi_types.py --check --check-coverage
  Push-Location frontend; npx oxlint; npm run test:coverage; npm run build; npm run test:e2e; Pop-Location
  ```
- **Commit**: `refactor(frontend): remove 3-role RBAC and safe-mode UI ceremony`

### Sesi S0-C — Fase 0 Docs & Parity
- **Prasyarat**: `S0-B` `[x]`.
- **File Target**: `[MODIFY]` `PRD.md` (FR-11.1 & NFR-2), `scripts/simulate_websocket_handshake.py`; `[REGEN]` `INDEX.md`, `STRUCTURE.md`.
- **Perintah Verifikasi**:
  ```powershell
  venv\Scripts\python.exe scripts/generate_ast_docs.py
  venv\Scripts\python.exe scripts/generate_ast_docs.py --check
  venv\Scripts\python.exe scripts/generate_design_tokens.py --check
  venv\Scripts\python.exe scripts/generate_openapi_types.py --check --check-coverage
  ```
- **Commit**: `docs(prd): align auth contract with single-owner authentication`

### Sesi S1-A — Fase 1A: Portability `MONIKA_HOME`, Non-Blocking Lifespan & Onboarding Standby
- **Prasyarat**: `S0-C` `[x]`.
- **File Target**:
  - `[MODIFY]` `src/monika/core/paths.py` (`is_packaged_runtime`, `get_monika_env_file`, `get_tier_marker_path`, `get_alembic_migrations_dir`, `get_quarantine_dir`, `get_config_seed_dir`, `seed_monika_home_configs`)
  - `[MODIFY]` 16 path-leak files (`G22`/`G35`): `core/config/env_file_manager.py`, `core/config/atomic_writer.py`, `core/config/settings.py`, `core/native/_ffi_loader.py`, `infrastructure/database/db.py`, `infrastructure/database/migrations/env.py`, `application/diagnostics/_doctor_db_probes.py`, `application/diagnostics/doctor.py`, `application/agent/startup_checks.py`, `application/orchestrator/builder.py`, `application/analysis/tools/handlers/execution_handlers.py`, `application/analysis/strategies/{registry,evidence_store,connors_rsi2_equity}.py`, `application/services/pairing_service.py` (line 33), `interfaces/cli/main.py`
  - `[MODIFY]` `src/monika/application/orchestrator/entrypoints.py` (`PID_FILE` cmdline guard `G40`), `src/monika/application/orchestrator/lifecycle.py` (Standby Mode + disarm `StartupWatchdog` + `promote_from_onboarding` `G17`/`G34`), `src/monika/interfaces/cli/commands/daemon_runner.py` (`--allow-onboarding` + `ModelCatalogStore` 0-key check `G33`), `src/monika/interfaces/dashboard/api.py` & `src/monika/application/services/onboarding_service.py` (non-blocking `_dashboard_lifespan` + `asyncio.timeout(5.0)` `G41`, programmatic Alembic `G44`, `GET /setup` redirect, Dual-Socket `run_dashboard_async(..., sockets=...)` `G49`)
- **Test Wajib**: Cold-boot foreign CWD + `MONIKA_HOME` terisolasi; offline PostgreSQL lifespan bind `<2s`; `PID_FILE` recycled PID check; programmatic Alembic 87+ tabel.
- **Perintah Verifikasi**: Gates 1–6 + 8 (100% branch coverage pada seluruh file tersentuh).
- **Commit**: `feat(runtime): add MONIKA_HOME portability, non-blocking lifespan, and onboarding standby`

### Sesi S1-B — Fase 1B: DB Migration `0010`, Device Auth, Anti-Double-Order & Telegram Poller Guard
- **Prasyarat**: `S1-A` `[x]`.
- **File Target**:
  - `[NEW]` `src/monika/core/security/device_tokens.py`, `src/monika/domain/ports/device_pairing_port.py`, `src/monika/domain/ports/node_lease_port.py`, `src/monika/infrastructure/database/domain_models/remote_nodes.py`, `src/monika/infrastructure/database/migrations/versions/0010_paired_devices_and_node_leases.py`, `src/monika/infrastructure/database/repositories/device_pairing_repository.py`
  - `[MODIFY]` `src/monika/infrastructure/database/domain_models/__init__.py`, `src/monika/infrastructure/database/models.py`, `src/monika/application/bootstrap.py`, `src/monika/core/security/http_auth.py`, `src/monika/interfaces/dashboard/middleware.py` (`NATIVE_TRUSTED_ORIGINS`, `X-Device-Token`, `X-Monika-Target-Node-Id` 409, `/pair/exchange` IP lockout), 4 file `routes/ws/{live_feed,agent_chat,logs,terminal_pty}.py` (`close_all_ws_for_device` `<100 ms`), `src/monika/application/scheduler/order_reconciler.py` + `src/monika/application/execution/service/executors/*.py` (prefix `N:<4-hex>|` + `FOREIGN_NODE_DETECTED` `G46`), `src/monika/core/config/_schemas_platform.py` (`TelegramConfig.polling_enabled: bool = True`), `config/settings.example.yaml`, `frontend/src/components/panels/config/settingsFieldCatalog.ts`, `src/monika/interfaces/telegram/controllers/lifecycle.py` (`G23`/`G48`)
- **Perintah Verifikasi**: Gates 1–6 + 10 (`alembic upgrade head` → `downgrade 0009_widen_model_provider_columns` → `upgrade head`) + `pytest tests/architecture/test_settings_keys_audit.py -q` + `Push-Location frontend; npx vitest run src/components/panels/config/__tests__/SchemaConfigEngine.test.tsx; Pop-Location`.
- **Commit**: `feat(security): add device tokens, migration 0010, anti-double-order guard, and telegram poller flag`

### Sesi S1-C — Fase 1C: Onboarding & Remote Services, EA Installer & Trial→Full Migration
- **Prasyarat**: `S1-B` `[x]`.
- **File Target**:
  - `[NEW]` `src/monika/infrastructure/brokers/ea_bridge/ea_installer.py` (UTF-16 BOM `origin.txt` → `terminal64.exe` + atomic copy `AIAgent_EA.ex5` + SHA-256 + `ea_heartbeat.txt`), `src/monika/infrastructure/network/remote_tunnel_manager.py` (ECDSA P-256 + Base64URL SHA-256 pin + Tailscale `100.x.y.z`/`*.ts.net` + CF Named Tunnel), `src/monika/application/services/onboarding_wizard_service.py` (probes + `models.yaml` auto-reconcile `G33` + `upgrade_trial_to_full` `G44`), `src/monika/application/services/remote_device_service.py` (QR 185B + OTP + instant revoke), `src/monika/application/services/node_coordination_service.py` (3-Layer Lease + Allowlist Sync `G45`), `src/monika/interfaces/dashboard/schemas/{onboarding,remote_devices}.py`, `src/monika/interfaces/dashboard/routes/{onboarding,remote_devices}.py`
  - `[MODIFY]` `src/monika/interfaces/dashboard/api.py` (register 2 router), `src/monika/interfaces/cli/subcommands/upgrade.py` (delegasi ke `OnboardingWizardService.upgrade_trial_to_full()`)
  - `[REGEN]` OpenAPI (`generate_openapi_types.py`) & AST docs (`generate_ast_docs.py`).
- **Perintah Verifikasi**: Gates 1–8 + 10 (100% branch coverage seluruh file baru & tersentuh).
- **Commit**: `feat(onboarding): add onboarding probes, EA 1-click installer, remote pairing, and Trial-to-Full migration`

### Sesi S2-A — Fase 2A: Frontend Local Fonts, `nativeBridge`, `nodeRegistry` & Atomic Node Switch
- **Prasyarat**: `S1-C` `[x]` + Persetujuan §5.2 (paket npm).
- **File Target**:
  - `[MODIFY]` `frontend/package.json`, `frontend/index.html` (hapus Google Fonts), `frontend/src/main.tsx` (impor `@fontsource/*` + `installGlobalWebViewInterceptors`)
  - `[NEW]` `frontend/src/lib/nativeBridge.ts`, `frontend/src/lib/nodeRegistry.ts` (+ unit tests 100% V8)
  - `[MODIFY]` 5 API/WS files (§4.5C), `frontend/src/store/dashboardStore.ts` (`resetForNodeSwitch`), `frontend/src/hooks/usePolling.ts` (idle 0-node), `frontend/src/components/panels/{ClosedTradesHistoryPanel,DecisionDossierModal}.tsx` (ganti `blob:` download & clipboard ke `nativeBridge`)
- **Perintah Verifikasi**: `Push-Location frontend; npx oxlint; npm run test:coverage; npm run build; Pop-Location`.
- **Commit**: `feat(frontend): add local fonts, nativeBridge, multi-node registry, and atomic node switch`

### Sesi S2-B — Fase 2B: Post-Install Onboarding Hub, Node Switcher & Mobile Remote Shell
- **Prasyarat**: `S2-A` `[x]`.
- **File Target**:
  - `[NEW]` `frontend/src/components/onboarding/{OnboardingHub,StepAiBrain,StepMt5Terminal,StepRemoteConnect,StepToolsAndProfile,SpotlightTour}.tsx`
  - `[NEW]` `frontend/src/components/nodes/{NodeSwitcherBar,AddNodeModal,RemoteDevicesCard,SyncToVpsModal}.tsx`
  - `[NEW]` `frontend/src/components/mobile/{MobileRemoteShell,MobileBottomNav,MobileCockpitView,MobilePositionsApprovals,MobileEmergencyKillCard,QrPairingWelcome}.tsx`
  - `[MODIFY]` `frontend/src/App.tsx`, `frontend/src/components/layout/Header.tsx`, `frontend/src/components/panels/settings/AppPreferencesTab.tsx`
  - `[NEW]` Vitest unit tests (100% V8) + Playwright Desktop & Mobile (`390x844`) E2E specs.
- **Perintah Verifikasi**: Gate 9 penuh (`oxlint`, `npm run test:coverage`, `npm run build`, `npm run test:e2e`).
- **Commit**: `feat(ui): add post-install onboarding hub, node switcher, and mobile remote shell`

### Sesi S3-A — Fase 3A: Tauri v2 Desktop Shell Core (`apps/monika-native/`)
- **Prasyarat**: `S2-B` `[x]` + Persetujuan §5.2 (Rust crates).
- **File Target**:
  - `[MODIFY]` `.gitignore` & `pyproject.toml` (`ruff.exclude` untuk `apps/monika-native/src-tauri/{target,gen}` — `G49`)
  - `[NEW]` `apps/monika-native/src-tauri/{Cargo.toml,tauri.conf.json,build.rs}`, `capabilities/{desktop,mobile}.json`, `icons/`, `src/{main.rs,lib.rs,commands.rs,keystore.rs,pinned_transport.rs,tray.rs}` + `#[cfg(test)]` unit tests.
- **Perintah Verifikasi**:
  ```powershell
  Push-Location apps\monika-native\src-tauri; cargo check --tests; cargo test; Pop-Location
  venv\Scripts\python.exe -m ruff check .
  ```
- **Commit**: `feat(desktop): add Tauri v2 shell core, DPAPI keystore, pinned transport, and tray`

### Sesi S3-B — Fase 3B: Rust Supervisors & Windows VPS Session-1 Autostart
- **Prasyarat**: `S3-A` `[x]`.
- **File Target**:
  - `[NEW]` `apps/monika-native/src-tauri/src/supervisors/{mod.rs,engine_supervisor.rs,postgres_supervisor.rs,tunnel_supervisor.rs,vps_autostart.rs}` + `#[cfg(test)]` unit tests (auto-port `8000..8099` & `5433..5499`, Win32 64-bit `CreateRestrictedToken`, `max_wal_size=512MB`, pre-update graceful stop, Task Scheduler `/it`, Private-Only LAN firewall `8443`).
- **Perintah Verifikasi**: `Push-Location apps\monika-native\src-tauri; cargo check --tests; cargo test; Pop-Location` + uji manual `Monika.exe` (Local, Remote-Only, Hybrid).
- **Commit**: `feat(desktop): add Rust engine, postgres, tunnel, and VPS Session-1 supervisors`

### Sesi S4-A — Fase 4A: Split Execution 19-Metode Gateway & EA Relay
- **Prasyarat**: `S3-B` `[x]`.
- **File Target**:
  - `[MODIFY]` `src/monika/infrastructure/brokers/mt5_remote_gateway_adapter.py` (override fail-closed `is_connected()` + tambah 8 metode hilang di §4.4E)
  - `[NEW]` `src/monika/infrastructure/brokers/mt5_gateway_server.py` (19 metode + `/ea/heartbeat`, `/ea/status`, `/ea/command` + Bearer fail-closed + idempotency + bind `127.0.0.1`/Tailscale only)
  - `[NEW]` Unit & integration tests 100% branch coverage (`tests/unit/infrastructure/brokers/test_mt5_gateway_parity.py`).
- **Perintah Verifikasi**: Gates 1–6 + 8 (100% branch coverage `mt5_remote_gateway_adapter.py` & `mt5_gateway_server.py`).
- **Commit**: `feat(brokers): complete 19-method split MT5 gateway with fail-closed EA relay`

### Sesi S4-B — Fase 4B: 1-Click Windows Installer & VPS Unattended
- **Prasyarat**: `S4-A` `[x]` + Persetujuan §5.2 (slim `pyproject.toml`/`requirements.txt` & installer artifacts).
- **File Target**:
  - `[NEW]` `installer/windows/build_runtime_bundle.py`, `apps/monika-native/src-tauri/nsis/hooks.nsh`, `installer/vps/install_vps_headless.ps1`
  - `[MODIFY]` `deploy/install_vps.sh` (`--unattended` + cetak ASCII QR & OTP pairing), `pyproject.toml`, `requirements.txt` (pindah `llmlingua`/`claude-agent-sdk` ke extras, bersihkan unused dari lean bundle)
  - `[NEW]` Unit tests untuk `build_runtime_bundle.py` (manifest SHA-256, 9 `config_seed/`, exclusion check).
- **Perintah Verifikasi**: Gates 1–8 + uji cold-install `Monika-Setup.exe` di Windows 11 & Windows Server 2022 bersih (`Administrator`).
- **Commit**: `feat(installer): add lean 1-click Windows installer and unattended VPS pairing`

### Sesi S5-A — Fase 5: Android Native Remote Companion (Tauri v2 Android)
- **Prasyarat**: `S4-B` `[x]`.
- **File Target**:
  - `[NEW]` `apps/monika-native/src-tauri/gen/android/` (generated + minimal `AndroidManifest.xml`: `CAMERA`, `USE_BIOMETRIC`, `POST_NOTIFICATIONS`, `INTERNET`), `apps/monika-native/src-tauri/src/mobile/remote_bridge.rs` (BiometricPrompt + `onResume` >5m re-lock, QR scanner 185B, Android Keystore, local notif).
- **Perintah Verifikasi**: `cargo test` + build APK/AAB (`cargo tauri android build` di CI `ubuntu-latest`) + uji fisik/emulator (1-Scan QR, failover Wi-Fi↔4G/5G, Biometric Approve, `Slide-to-Kill`, instant Revoke).
- **Commit**: `feat(android): add Tauri v2 Android remote companion with QR pairing and biometric controls`

### Sesi S6-A — Fase 6: Gate 11 Simulation, CI Release ($0) & Final Contract Sync
- **Prasyarat**: `S5-A` `[x]`.
- **File Target**:
  - `[NEW]` `.github/workflows/release-native.yml` ($0 + CI MSVC `pgvector` + SignPath OSS + `latest.json`)
  - `[MODIFY]` `PRD.md` (tambah FR-12 Native Windows/Android, VPS/Hybrid & 1-Click Installer), `DESIGN.md` (4 permukaan: Web, Desktop Native, Android Remote, 1-Screen Installer), `docs/designs/SITEMAP.md` (ubah status dokumen ini → `Implemented`)
  - `[EPHEMERAL — JANGAN DI-COMMIT]` `scratch/verify_hybrid_remote_parity.py` (Gate 11 simulation penuh)
- **Skenario Wajib Gate 11 (`scratch/verify_hybrid_remote_parity.py`)**:
  1. Cold boot `MONIKA_HOME` → Onboarding Standby Mode → 1 Gemini key → `models.yaml` auto-reconcile → `promote_from_onboarding()` → `Paper Trading` berjalan.
  2. Dual-node conflict test: Layer 1 DB lease + Layer 2 Peer probe + Layer 3 MT5 comment `N:<other>|` → `OrderReconciler` memicu `FOREIGN_NODE_DETECTED` fail-closed tanpa menyentuh trade manual (`magic=0`).
  3. Atomic Node Switch: request dengan `X-Monika-Target-Node-Id` lama → `HTTP 409 Conflict`.
  4. Emergency Kill-Switch (`<500 ms` warm, `ESTOP` written) & instant 4-channel WS Revoke (`<100 ms`, code `1008`).
  5. Split Gateway 19-metode + EA Heartbeat timeout fail-closed.
  6. SQLite → PostgreSQL 16 `upgrade_trial_to_full()` (row-count parity 100%, 3 `TSVECTOR`, 74+ `setval()`).
- **Perintah Verifikasi**: Seluruh **Gates 1–12** (`AGENTS.md §3.2`) + `scratch/verify_hybrid_remote_parity.py` hijau 100%.
- **Commit**: `ci(release): add $0 Windows and Android native release pipeline and sync PRD FR-12`

---

## 7. Matriks Verifikasi Akhir (`AGENTS.md §3.2` Gates 1–12)

| Gate | Perintah (Windows PowerShell 5.1) | Kriteria Lulus |
|---|---|---|
| **1–2** | `venv\Scripts\python.exe -m ruff check .` & `ruff format --check <changed>` | 0 error, 0 drift |
| **3** | `venv\Scripts\lint-imports.exe` | 20/20 contracts kept |
| **4** | `$env:NODE_OPTIONS='--max-old-space-size=4096'; npx pyright` | 0 error baru vs baseline |
| **5** | `coverage run --branch --source=src/monika -m pytest <tests> -n 0 -q` + `coverage report --fail-under=100` | Literal 100% stmt+branch |
| **6** | `venv\Scripts\python.exe -m pytest tests -q -n 2 --dist worksteal -m "not live and not network"` | 0 regresi |
| **7** | `generate_ast_docs.py --check`, `generate_design_tokens.py --check`, `generate_openapi_types.py --check --check-coverage` | 0 drift, 100% schema coverage |
| **8** | `venv\Scripts\python.exe -m monika.interfaces.cli.main doctor --offline` | `SYSTEM HEALTHY` (exit 0) |
| **9** | `Push-Location frontend; npx oxlint; npm run test:coverage; npm run build; npm run test:e2e; Pop-Location` | 0 lint, 100% V8, Desktop + Mobile E2E hijau |
| **10** | Programmatic `alembic upgrade head` → `downgrade 0009` → `upgrade head` + `test_postgresql_parity.py` (DB disposable) | 91 tabel paritas SQLite & PG16 |
| **11** | `venv\Scripts\python.exe -m pytest tests/e2e/ -q` + `venv\Scripts\python.exe scratch/verify_hybrid_remote_parity.py` | 100% skenario live & fail-closed lulus |
| **12** | `cargo check --tests; cargo test` pada `monika_core_rs` & `apps/monika-native/src-tauri` + `pytest tests/unit/core/native/ -q` | 0 gagal |
