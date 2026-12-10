# Architectural Design Specification: Automated `AIAgent_EA` Compile, Multi-Terminal Sync & Safe MT5 Restart

> **Feature**: `ea_auto_compile_sync_and_restart`
> **Version**: 1.1 (Goldfish `egm-design` Audited & Resolved)
> **Status**: `Implemented`
> **Target Subsystems**: `domain/ports`, `core/config`, `infrastructure/brokers/ea_bridge`, `infrastructure/database/repositories`, `application/analysis/tools/handlers`, `interfaces/cli`, `.pre-commit-config.yaml`, `config`, `PRD.md`
> **Parent Authority**: [PRD.md](../../PRD.md), [AGENTS.md](../../AGENTS.md), [`.importlinter`](../../.importlinter)

---

## 1. Problem Statement

Currently, modifying [`AIAgent_EA.mq5`](../../src/monika/infrastructure/brokers/ea_bridge/AIAgent_EA.mq5) requires manual intervention:
1. Compiling `.mq5` -> `.ex5` manually in MetaEditor (or invoking the LLM tool `handle_compile_mql5_ea`, whose stale `.ex5` check `ex5_path.exists()` can falsely report success if a prior `.ex5` exists on disk).
2. Manually syncing the updated `.ex5` / `.mq5` into MetaTrader 5's `MQL5/Experts/` data folder outside initial onboarding (`OnboardingWizardService.install_ea`).
3. Restarting an already-running `terminal64.exe` process so MetaTrader 5 reloads the updated `.ex5` binary into active chart memory (without interrupting live active trades).

## 2. Safety & Architecture Invariants (`AGENTS.md` §1 & `.importlinter`)

1. **Fail-Closed Compile Verification:** Never treat a pre-existing `.ex5` as a successful compile. Compilation backs up prior `.ex5` bytes (restoring on failure), writes compile log to an isolated temp file via `tempfile.mkstemp`, invokes `MetaEditor64.exe /compile:<mq5> /log:<tmp_log>`, requires `Result:\s*0\s+error` in decoded log + non-empty updated `.ex5` (`st_mtime_ns >= compile_start_ns`), and checks a source SHA-256 stamp (`get_data_dir() / "cache" / "ea_compile_stamp.json"`) alongside a 2s git-checkout mtime slack so git checkouts never trigger spurious recompiles.
2. **Isolated-Subprocess Exposure Guard Before MT5 Restart (`AGENTS.md` §1):**
   - `MetaTrader5` C-extension IPC is process-global; probing in-process would corrupt `MT5Client`. Probe ONLY in a short isolated child module (`python -m monika.infrastructure.brokers.ea_bridge._mt5_probe --terminal-exe <path>`) returning JSON `{ok, account_login, trade_mode, positions_total, orders_total}`.
   - Unless `allow_restart_with_open_positions=True` (`--force-restart`), **defer/skip restart cleanly** (`restart_skipped_reason`) whenever open broker positions > 0 OR pending orders > 0 OR broker probe cannot confirm zero live exposure — while still installing `.ex5`/`.mq5` atomically on disk for next clean start.
3. **UAC-Safe Graceful Shutdown + Preserved CLI/CWD Relaunch:** Match running processes strictly via `psutil.process_iter(["pid", "exe", "cmdline", "cwd"])` (`os.path.normcase(proc_exe) == os.path.normcase(str(terminal_exe))`), handling `AccessDenied`/`NoSuchProcess` fail-closed (`process_access_denied`). Capture `orig_cmdline` and `orig_cwd` BEFORE closing; terminate gracefully via `taskkill /PID <pid>` (WITHOUT `/F`, sending Windows `WM_CLOSE` cleanly with zero hard `/F` fallback by default so `Default.chr` and chart attachments save cleanly), wait up to `15s` via `psutil.wait_procs`, abort safely on timeout (`graceful_shutdown_timeout`), relaunch detached preserving `cmdline`/`cwd`, and verify MT5 reconnect/re-auth (via subprocess `_mt5_probe` / re-login if credentials configured) + fresh `ea_heartbeat.txt` (`ts >= restart_ts - 2`, `magic == expected_magic`).
4. **Idempotency (Zero Restart Loops):** Only deploy to terminals where `.ex5` SHA-256 differs (`prev_ex5_sha != new_ex5_sha`) and only restart running terminals whose `.ex5` actually changed during this sync pass.
5. **Clean Architecture & Tooling Boundaries:** Pure DTOs & `BrokerEaInstallerPort` extensions live in `domain/ports/onboarding_infra_port.py`; compiler, probe module, & terminal restart live in `infrastructure/brokers/ea_bridge/`; CLI (`monika sync-ea`), daemon sidecar boot (`ensure_runtime_sidecars`), and `handle_compile_mql5_ea` all invoke `BrokerEaInstallerPort` via `resolve_port(...)` (zero infra imports in `application`/`interfaces`).
6. **Cross-Platform Git Hook & Test Isolation:** Pre-commit runs via cross-platform `python -m monika.interfaces.cli.main sync-ea --pre-commit` (no-op exit `0` when non-Windows/`MetaEditor64.exe` unavailable; forces `auto_restart=False`; fails cleanly if `.ex5` regenerated unstaged so developer stages it). `--watch` accepts injectable stop hook / `max_iterations` for 100% hermetic branch coverage with zero `# pragma: no cover`.

## 3. Component Design

1. **Domain Ports ([`src/monika/domain/ports/onboarding_infra_port.py`](../../src/monika/domain/ports/onboarding_infra_port.py)):**
   - Frozen DTOs: `EaCompileResultDTO`, `TerminalSyncItemDTO`, `EaSyncResultDTO`.
   - Extend `BrokerEaInstallerPort` with `compile_ea_if_needed(...)` and `sync_and_deploy_ea(...)`.
2. **Infrastructure Engine ([`src/monika/infrastructure/brokers/ea_bridge/_ea_compiler_and_restart.py`](../../src/monika/infrastructure/brokers/ea_bridge/_ea_compiler_and_restart.py) & [`ea_installer.py`](../../src/monika/infrastructure/brokers/ea_bridge/ea_installer.py)):**
   - `decode_mql5_text_file(path)`: unified UTF-16 BOM / UTF-16LE / UTF-8-sig decoder shared with `origin.txt` parser and compile log reader.
   - `find_metaeditor_binary(...)`: resolves `MT5_PATH` sibling `MetaEditor64.exe`/`metaeditor64.exe`/`metaeditor.exe`, discovered terminal install directories, and standard Program Files paths.
   - `compile_mql5_source(...)`: timestamp/force-gated headless compilation with backup-and-restore failure isolation and strict log `Result: 0 errors` validation.
   - `sync_and_deploy_ea(...)`: compiles `.mq5` if needed (skipped safely in packaged runtime where only bundled `.ex5` exists), discovers all MetaQuotes terminals, atomically updates `AIAgent_EA.ex5` (and syncs companion `AIAgent_EA.mq5` when present alongside `.ex5`), and invokes `restart_mt5_terminal_safely(...)` for any running terminal whose `.ex5` changed.
3. **Config Schema & Defaults ([`_schemas_trading.py`](../../src/monika/core/config/_schemas_trading.py), [`config/settings.example.yaml`](../../config/settings.example.yaml)):**
   - Add `auto_sync_ea: bool = True` and `auto_restart_mt5_on_ea_update: bool = True` on `ExecutionConfig`.
4. **Unified Integration Entry Points:**
   - **Daemon Startup (`service_operator_store_repository.py` -> `ensure_runtime_sidecars`):** Runs `sync_and_deploy_ea` cleanly on `monika run` / Tauri desktop backend boot when `execution.auto_sync_ea` is enabled (warning-only fail-safe on offline hosts without MT5).
   - **LLM Tool (`execution_handlers.py` -> `handle_compile_mql5_ea`):** Reuses shared compiler & optional deploy/restart without duplicating `MetaEditor64.exe` logic (retaining backwards-compatible fallback if DI container isn't initialized in lightweight unit tests).
   - **CLI Command (`monika sync-ea`) & Git Pre-Commit Hook ([`.pre-commit-config.yaml`](../../.pre-commit-config.yaml)):**
     - `monika sync-ea [--force] [--no-compile] [--no-restart] [--force-restart] [--watch] [--interval 1.0] [--pre-commit] [--json]`
     - Local pre-commit hook on `AIAgent_EA.mq5` runs `venv/Scripts/python.exe -m monika.interfaces.cli.main sync-ea --pre-commit` (gracefully no-op exit 0 on non-Windows/CI hosts lacking `MetaEditor64.exe`).
     - `--watch` polls `AIAgent_EA.mq5` (`st_mtime_ns`/SHA-256) every `interval` seconds so edits in an editor auto-compile, auto-deploy, and auto-restart live MT5 immediately.
5. **PRD Alignment:** Extend `PRD.md` `FR-12.2` cleanly to document automated headless `.mq5` compilation, multi-terminal `AIAgent_EA` sync, and safe guarded `terminal64.exe` restart.

## 4. Real Live Verification Plan

After unit/contract/architecture/lint/type/100%-coverage gates pass:
1. Temporarily inspect live running FBS MT5 terminal (`PID`, `AIAgent_EA.ex5` version currently `27,282 B` from `26/10/2026` lacking `|magic=20250101` in `ea_heartbeat.txt`).
2. Test actual `compile_ea_if_needed` (including both clean compile & negative compile-error rejection test on synthetic invalid `.mq5` in `tmp_path`).
3. Run live `monika sync-ea` against real running FBS MT5 terminal: verify `AIAgent_EA.ex5` (`41,882 B`) and `AIAgent_EA.mq5` update atomically in `776D2ACDFA4F66FAF3C8985F75FA9FF6\MQL5\Experts\`, observe `terminal64.exe` PID gracefully terminate & relaunch with a **new PID**, verify `ea_heartbeat.txt` updates post-restart with **`|magic=20250101`**, verify `MQL5\Logs\YYYYMMDD.log` confirms new EA initialization, verify `MT5Client` reconnects cleanly, and verify running `monika sync-ea` a second time is idempotent (`0` restarts).
4. Also test `.mq5` modification -> auto-recompile -> auto-deploy -> auto-restart round-trip safely (restoring exact clean `AIAgent_EA.mq5` + `.ex5` afterward) so the full edit-to-MT5-reload cycle is empirically proven end to end.
