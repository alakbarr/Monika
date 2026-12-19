# ==============================================================================
# Package: monika.core.telemetry
# File: doctor.py
# Description: Canonical Diagnostic and Self-Healing Telemetry Engine for Monika.
# ==============================================================================

"""
Canonical diagnostic and self-healing telemetry engine for Monika.
Integrates runtime environment, filesystem, MT5, database schema, API, dependency,
vault permissions, and supervisor health checks.
"""

from __future__ import annotations

import asyncio
import datetime
import logging
import os
import shutil
import sys
import urllib.parse
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional

logger = logging.getLogger("Monika.Core.Telemetry.Doctor")


@dataclass
class DiagnosticItem:
    category: str
    name: str
    status: str  # "OK", "WARN", "FAIL", "FIXED", "INFO"
    message: str
    fixable: bool = False
    details: Optional[str] = None


class SystemDoctor:
    """Performs deep environmental and functional sanity checks with unified StartupChecker and auto-fix."""

    def __init__(self, fix: bool = False, live_probes: bool = True, verbose: bool = False):
        self.fix = fix
        self.live_probes = live_probes
        self.verbose = verbose
        self.diagnostics: List[DiagnosticItem] = []

    def _record(
        self,
        category: str,
        name: str,
        status: str,
        message: str,
        fixable: bool = False,
        details: Optional[str] = None,
    ) -> None:
        self.diagnostics.append(
            DiagnosticItem(
                category=category,
                name=name,
                status=status,
                message=message,
                fixable=fixable,
                details=details,
            )
        )

    def check_runtime_environment(self, settings: Optional[dict] = None) -> None:
        """Verify Python runtime, MONIKA_HOME/DATA_DIR boundaries, vault permissions, and Guardian/Watchdog."""
        # 1. Python version check
        py_ver = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
        if sys.version_info >= (3, 11):
            self._record("Environment", "Python-Version", "OK", f"Python runtime verified: v{py_ver}")
        else:
            self._record("Environment", "Python-Version", "WARN", f"Python version v{py_ver} < 3.11 recommended.")

        # 2. MONIKA_HOME / DATA_DIR isolation check
        from monika.core import paths as core_paths

        isolated_data = (
            bool(os.environ.get("MONIKA_HOME", "").strip())
            or bool(os.environ.get("MONIKA_DATA_DIR", "").strip())
            or core_paths.is_packaged_runtime()
        )
        data_dir = core_paths.get_data_dir() if isolated_data else core_paths.DATA_DIR

        if data_dir.exists() and os.access(str(data_dir), os.W_OK):
            self._record("Environment", "DataDir-Writable", "OK", f"Data directory verified and writable ({data_dir}).")
        else:
            self._record(
                "Environment", "DataDir-Writable", "WARN", f"Data directory not writable or missing ({data_dir})."
            )

        # 3. Credential Vault file permissions check
        vault_path = data_dir / "vault"
        if vault_path.exists():
            try:
                mode = vault_path.stat().st_mode
                if os.name != "nt" and (mode & 0o077):
                    self._record(
                        "Security",
                        "Vault-Permissions",
                        "WARN",
                        f"Vault directory {vault_path} permissions too open ({oct(mode)}).",
                    )
                else:
                    self._record(
                        "Security",
                        "Vault-Permissions",
                        "OK",
                        f"Vault directory storage boundaries verified ({vault_path}).",
                    )
            except Exception as e:
                self._record("Security", "Vault-Permissions", "WARN", f"Vault access check note: {e}")
        else:
            self._record("Security", "Vault-Permissions", "INFO", "Vault directory not yet initialized.")

        # 4. Multi-Process Guardian / Watchdog status check
        pid_file = core_paths.get_logs_dir() / "trading_agent.pid"
        if not pid_file.exists():
            pid_file = data_dir / "trading_agent.pid"
        if pid_file.exists():
            try:
                pid = int(pid_file.read_text(encoding="utf-8").strip())
                self._record("Supervisor", "Primary-Daemon", "OK", f"Primary daemon lock registered (PID {pid}).")
            except Exception:
                self._record("Supervisor", "Primary-Daemon", "INFO", "Daemon lock file present but unparsed.")
        else:
            self._record("Supervisor", "Primary-Daemon", "INFO", "No active primary daemon PID lock.")

        # 5. Native Rust Accelerator status check
        from monika.core.native.rust_bridge import (
            QLIB158_FACTOR_COUNT,
            is_rust_accelerator_available,
            qlib158_factor_count,
        )

        if is_rust_accelerator_available():
            native_qlib = qlib158_factor_count()
            if native_qlib is not None and native_qlib != QLIB158_FACTOR_COUNT:
                self._record(
                    "Environment",
                    "Native-Accelerator",
                    "WARN",
                    f"Rust C-ABI Qlib-158 count drift: native={native_qlib}, python={QLIB158_FACTOR_COUNT}.",
                )
            else:
                self._record(
                    "Environment", "Native-Accelerator", "OK", "Rust C-ABI native kernel (monika_core_rs) active."
                )
        else:
            self._record(
                "Environment",
                "Native-Accelerator",
                "INFO",
                "Vectorized NumPy fallback active (monika_core_rs binary not loaded).",
            )

    async def check_directories(self) -> None:
        """Verify required directories exist and are writable."""
        from monika.core.paths import get_base_dir, get_repo_root, is_packaged_runtime

        use_base = bool(os.environ.get("MONIKA_HOME", "").strip()) or is_packaged_runtime()
        base_dir = str(get_base_dir() if use_base else get_repo_root())
        tool_spill_dir = os.path.join(base_dir, "data", "tool_spill")
        legacy_spill_dir = os.path.join(base_dir, "data", "spill")
        has_tool_spill = await asyncio.to_thread(os.path.exists, tool_spill_dir)
        has_legacy_spill = await asyncio.to_thread(os.path.exists, legacy_spill_dir)
        req_dirs = [
            os.path.join(base_dir, "skills", "trading", "playbooks"),
            os.path.join(base_dir, "skills", "trading", "playbooks", "archive"),
            os.path.join(base_dir, "data"),
            os.path.join(base_dir, "config"),
            os.path.join(base_dir, "logs"),
            tool_spill_dir if has_tool_spill or not has_legacy_spill else legacy_spill_dir,
        ]
        for d in req_dirs:
            if await asyncio.to_thread(os.path.exists, d):
                self._record("Filesystem", f"dir:{os.path.basename(d)}", "OK", f"Directory exists: {d}")
            else:
                if self.fix:
                    try:
                        await asyncio.to_thread(os.makedirs, d, exist_ok=True)
                        self._record("Filesystem", f"dir:{os.path.basename(d)}", "FIXED", f"Created directory: {d}")
                    except Exception as e:
                        self._record("Filesystem", f"dir:{os.path.basename(d)}", "FAIL", f"Failed to create: {e}")
                else:
                    self._record(
                        "Filesystem",
                        f"dir:{os.path.basename(d)}",
                        "WARN",
                        f"Missing directory: {d}",
                        fixable=True,
                    )

    def check_dependencies(self, settings: Optional[dict] = None) -> None:
        """Verify system binaries and critical python packages with tier awareness."""
        from monika.core.config.settings import get_installation_tier

        tier = get_installation_tier(settings or {})

        # Check Node.js and npm for dashboard
        node_path = shutil.which("node")
        npm_path = shutil.which("npm")
        if node_path and npm_path:
            self._record("Dependencies", "Node/NPM", "OK", f"Dashboard prerequisites available ({node_path})")
        elif tier == "trial":
            self._record(
                "Dependencies",
                "Node/NPM",
                "INFO",
                "Node/npm optional in Trial package (using CLI + Telegram).",
            )
        else:
            self._record(
                "Dependencies",
                "Node/NPM",
                "WARN",
                "Node.js or npm not found. Dashboard frontend build may fail.",
                details="Install Node.js LTS if running the local web dashboard.",
            )

        # Check MetaTrader5 Python package or Linux RPC bridge via DiagnosticsRuntimePort
        try:
            from monika.core.container import resolve_port
            from monika.domain.ports.diagnostics_runtime_port import DiagnosticsRuntimePort

            sdk_probe = resolve_port("diagnostics_runtime_port", DiagnosticsRuntimePort).probe_broker_terminal_sdk()
            if sdk_probe.error:
                raise RuntimeError(sdk_probe.error)
            if sdk_probe.native_available:
                self._record(
                    "Dependencies",
                    "MetaTrader5-Pkg",
                    "OK",
                    f"MetaTrader5 native Python package installed (v{sdk_probe.version}).",
                )
            elif sdk_probe.rpc_bridge_available:
                self._record(
                    "Dependencies", "MetaTrader5-Pkg", "OK", "MetaTrader5 Linux RPC bridge (mt5linux) available."
                )
            elif tier == "trial":
                self._record(
                    "Dependencies",
                    "MetaTrader5-Pkg",
                    "INFO",
                    "Internal Paper Trading Sandbox active (native MT5 binary optional).",
                )
            else:
                self._record(
                    "Dependencies",
                    "MetaTrader5-Pkg",
                    "WARN",
                    "MetaTrader5 native package or mt5linux not installed.",
                    details="For Windows: pip install MetaTrader5. For Linux VPS: pip install mt5linux",
                )
        except Exception as e:
            if tier == "trial":
                self._record("Dependencies", "MetaTrader5-Pkg", "INFO", "Paper Trading simulation sandbox active.")
            else:
                self._record(
                    "Dependencies",
                    "MetaTrader5-Pkg",
                    "WARN",
                    f"MetaTrader5 check error: {e}",
                    details="For Windows: pip install MetaTrader5. For Linux VPS: pip install mt5linux",
                )

    def check_market_session(self) -> None:
        """Checks whether the global financial markets are open or in weekend closure."""
        from monika.application.validation.data_validator import is_forex_market_closed

        now_utc = datetime.datetime.now(datetime.timezone.utc)
        is_weekend = is_forex_market_closed(now_utc)
        if is_weekend:
            self._record(
                "Market",
                "SessionStatus",
                "WARN",
                "Forex market currently CLOSED for weekend. Evaluation & crypto active.",
            )
        else:
            self._record("Market", "SessionStatus", "OK", "Forex & global financial markets are OPEN.")

    def check_configuration(self, settings: dict) -> None:
        """Check settings.yaml and modular split files."""
        try:
            from monika.core.config.trading_mode import resolve_trading_mode

            if resolve_trading_mode(settings).is_paper:
                self._record("Config", "paper_trading", "OK", "Safety guard active (paper_trading.enabled: true).")
            else:
                self._record(
                    "Config", "paper_trading", "WARN", "paper_trading.enabled is False or missing. Live trading mode!"
                )

            llm_cfg = settings.get("llm", {})
            roles = llm_cfg.get("task_roles", {})
            if roles:
                self._record("Config", "llm.task_roles", "OK", f"{len(roles)} task roles mapped in configuration.")
            else:
                self._record("Config", "llm.task_roles", "WARN", "No task_roles defined in llm configuration.")

            # Port collision prevention (Dashboard, Guardian, TimesFM Sidecar)
            guardian_cfg = settings.get("guardian") or settings.get("system", {}).get("guardian") or {}
            if isinstance(guardian_cfg, dict):
                guardian_port = int(os.getenv("GUARDIAN_PORT") or guardian_cfg.get("port", 8001))
            else:
                guardian_port = int(os.getenv("GUARDIAN_PORT") or getattr(guardian_cfg, "port", 8001))

            from monika.core.config.settings import get_timesfm_config

            tfm_cfg = get_timesfm_config(settings)
            tfm_url = str(tfm_cfg.get("sidecar_url", "http://127.0.0.1:8002"))
            tfm_port = urllib.parse.urlparse(tfm_url).port or 8002

            dashboard_port = int(os.getenv("DASHBOARD_PORT") or settings.get("dashboard", {}).get("port", 8000))

            if guardian_port == tfm_port:
                self._record(
                    "Config",
                    "port_allocation",
                    "FAIL",
                    f"Port collision: Guardian (port {guardian_port}) and TimesFM Sidecar ({tfm_url}) share port {guardian_port}! Configure timesfm.sidecar_url on port 8002.",
                )
            elif guardian_port == dashboard_port:
                self._record(
                    "Config",
                    "port_allocation",
                    "FAIL",
                    f"Port collision: Guardian and Dashboard share port {guardian_port}!",
                )
            elif tfm_port == dashboard_port:
                self._record(
                    "Config",
                    "port_allocation",
                    "FAIL",
                    f"Port collision: TimesFM Sidecar and Dashboard share port {dashboard_port}!",
                )
            else:
                self._record(
                    "Config",
                    "port_allocation",
                    "OK",
                    f"Dedicated ports isolated (Dashboard: {dashboard_port}, Guardian: {guardian_port}, TimesFM: {tfm_port}).",
                )

        except Exception as e:
            self._record("Config", "settings.yaml", "FAIL", f"Configuration parsing error: {e}")

    def check_credentials(self, settings: dict) -> None:
        """Check API keys and credential definitions in environment without reading .env directly."""
        providers = [
            ("GEMINI_API_KEY", "Google Gemini"),
            ("ANTHROPIC_API_KEY", "Anthropic Claude"),
            ("OPENAI_API_KEY", "OpenAI"),
            ("GROQ_API_KEY", "Groq"),
            ("DEEPSEEK_API_KEY", "DeepSeek"),
        ]
        active_count = 0
        for env_var, name in providers:
            has_key = (
                bool(os.getenv(env_var))
                or (env_var == "GEMINI_API_KEY" and bool(os.getenv("GEMINI_API_KEYS")))
                or (env_var == "GROQ_API_KEY" and bool(os.getenv("GROQ_API_KEYS")))
                or (env_var == "ANTHROPIC_API_KEY" and bool(os.getenv("ANTHROPIC_API_KEYS")))
            )
            if has_key:
                self._record("Credentials", env_var, "OK", f"{name} API key configured.")
                active_count += 1
            else:
                self._record("Credentials", env_var, "WARN", f"{name} ({env_var}) not set in environment.")

        # Check subscription & gateway providers (OpenCode, Codex, Claude Agent CLI)
        try:
            import subprocess

            from monika.core.container import resolve_port
            from monika.core.security.credential_vault import vault
            from monika.domain.ports.diagnostics_runtime_port import DiagnosticsRuntimePort

            auth_snap = resolve_port("diagnostics_runtime_port", DiagnosticsRuntimePort).inspect_cli_auth_providers()

            if auth_snap.agy_binary:
                if auth_snap.agy_bridge_healthy:
                    self._record(
                        "Credentials",
                        "ANTIGRAVITY_CLI",
                        "OK",
                        f"Official Antigravity CLI ({auth_snap.agy_binary}) & ACP Bridge active (tier={auth_snap.agy_bridge_tier}).",
                    )
                    active_count += 1
                elif auth_snap.agy_cli_authenticated:
                    self._record(
                        "Credentials",
                        "ANTIGRAVITY_CLI",
                        "OK",
                        f"Official Antigravity CLI authenticated (tier={auth_snap.agy_cli_tier}); "
                        "local ACP bridge idle (auto-starts on run).",
                    )
                    active_count += 1
                else:
                    self._record(
                        "Credentials",
                        "ANTIGRAVITY_CLI",
                        "INFO",
                        f"Antigravity CLI found at {auth_snap.agy_binary}; session not authenticated ({auth_snap.agy_cli_message}).",
                    )

            if (
                os.getenv("OPENCODE_API_KEY")
                or vault.get_secret("OPENCODE_API_KEY")
                or auth_snap.opencode_oauth_configured
            ):
                self._record("Credentials", "OPENCODE_API_KEY", "OK", "OpenCode Go/Zen credentials configured.")
                active_count += 1

            if auth_snap.opencode_cli_v2_ready:
                self._record(
                    "Credentials",
                    "OPENCODE_CLI",
                    "OK",
                    f"OpenCode v2 CLI ({auth_snap.opencode_cli_version}) ready for keyless Free Tier (ACP).",
                )
                active_count += 1
            elif auth_snap.opencode_cli_binary:
                self._record(
                    "Credentials",
                    "OPENCODE_CLI",
                    "WARN",
                    f"OpenCode CLI at {auth_snap.opencode_cli_binary} is not v2+ "
                    f"({auth_snap.opencode_cli_version or 'unknown'}); run 'npm install -g @opencode/cli'.",
                )

            if os.getenv("CODEX_ACCESS_TOKEN") or auth_snap.codex_oauth_configured or auth_snap.codex_cli_auth_exists:
                self._record("Credentials", "CODEX_OAUTH", "OK", "ChatGPT Codex subscription credentials available.")
                active_count += 1

            claude_bin = os.getenv("CLAUDE_CLI_PATH") or os.getenv("OPENCODE_CLAUDE_PATH") or shutil.which("claude")
            if claude_bin:
                try:
                    ver = subprocess.run(
                        [claude_bin, "--version"],
                        capture_output=True,
                        text=True,
                        timeout=2.0,
                        stdin=subprocess.DEVNULL,
                    )
                    claude_creds_path = Path.home() / ".claude" / ".credentials.json"
                    if ver.returncode == 0 and claude_creds_path.exists():
                        self._record(
                            "Credentials",
                            "CLAUDE_AGENT_CLI",
                            "OK",
                            f"Claude CLI ({ver.stdout.strip()}) & credentials detected.",
                        )
                        active_count += 1
                    elif ver.returncode == 0:
                        self._record(
                            "Credentials",
                            "CLAUDE_AGENT_CLI",
                            "INFO",
                            f"Claude CLI ({ver.stdout.strip()}) found; run 'claude auth login' if using claude_agent.",
                        )
                except Exception as exc:
                    logger.debug("Claude CLI version probe skipped: %s", exc)
        except Exception as exc:
            logger.debug("Claude CLI discovery probe skipped: %s", exc)

        if active_count == 0:
            self._record(
                "Credentials",
                "LLM_PROVIDERS",
                "FAIL",
                "No AI provider API keys found. Agent cannot execute reasoning tasks.",
            )

    def check_mt5(self, settings: dict) -> None:
        """Check MT5 terminal and account settings."""
        from monika.core.config.settings import get_paper_trading_config, resolve_mt5_config

        mt5_cfg = resolve_mt5_config(settings)
        is_paper = bool(get_paper_trading_config(settings).get("enabled", True))

        mt5_path = os.getenv("MT5_PATH") or mt5_cfg.get("path")
        if mt5_path and os.path.exists(mt5_path):
            self._record("MT5", "MT5_PATH", "OK", f"MT5 terminal binary located at: {mt5_path}")
        elif is_paper:
            self._record(
                "MT5",
                "MT5_PATH",
                "INFO",
                "MT5 terminal binary not found (Paper trading active, MT5 optional).",
            )
        else:
            self._record(
                "MT5",
                "MT5_PATH",
                "WARN",
                "MT5 terminal path not found.",
                details="Set MT5_PATH in environment or settings.yaml:mt5.path.",
            )

        account = os.getenv("MT5_ACCOUNT") or os.getenv("MT5_LOGIN") or mt5_cfg.get("login")
        if account:
            self._record("MT5", "MT5_ACCOUNT", "OK", f"Account configured: {account}")
        elif is_paper:
            self._record("MT5", "MT5_ACCOUNT", "INFO", "Paper trading mode (broker login optional).")
        else:
            self._record(
                "MT5", "MT5_ACCOUNT", "WARN", "MT5 account login missing.", details="Set MT5_ACCOUNT in environment."
            )

        # Broker UTC Offset resolver configuration
        try:
            from monika.core.container import resolve_port
            from monika.domain.ports.diagnostics_runtime_port import DiagnosticsRuntimePort

            offset_hours = resolve_port(
                "diagnostics_runtime_port", DiagnosticsRuntimePort
            ).get_configured_broker_offset_hours(settings)
            self._record(
                "MT5",
                "BROKER_UTC_OFFSET",
                "OK",
                f"Broker UTC offset configured: {offset_hours:+.1f}h (BrokerTimeResolver active).",
            )
        except Exception as e:
            self._record(
                "MT5",
                "BROKER_UTC_OFFSET",
                "FAIL",
                f"Broker UTC offset unconfigured: {e}",
                details="Set trading.mt5.broker_utc_offset_hours in settings.yaml.",
            )

    async def check_database_migrations(self) -> None:
        from monika.application.diagnostics._doctor_db_probes import check_database_migrations

        await check_database_migrations(self)

    async def check_startup_checker_suite(self, settings: dict) -> None:
        from monika.application.diagnostics._doctor_db_probes import check_startup_checker_suite

        await check_startup_checker_suite(self, settings)

    def check_wal_integrity_and_repair(self) -> None:
        from monika.application.diagnostics._doctor_db_probes import check_wal_integrity_and_repair

        check_wal_integrity_and_repair(self)

    def check_database_url_and_offline_integrity(self, settings: Optional[dict] = None) -> None:
        from monika.application.diagnostics._doctor_db_probes import (
            check_database_url_and_offline_integrity,
        )

        check_database_url_and_offline_integrity(self, settings)

    async def check_price_data_integrity(self) -> None:
        from monika.application.diagnostics._doctor_db_probes import check_price_data_integrity

        await check_price_data_integrity(self)

    async def check_delivery_dead_letters(self) -> None:
        from monika.application.diagnostics._doctor_db_probes import check_delivery_dead_letters

        await check_delivery_dead_letters(self)

    async def run_diagnostics(self) -> List[DiagnosticItem]:
        """Runs the entire unified battery of doctor checks."""
        from monika.core.config.settings import load_all_config

        try:
            settings = load_all_config()
        except Exception as e:
            settings = {}
            self._record("Config", "load_all_config", "FAIL", f"Error loading settings: {e}")

        self.check_runtime_environment(settings)
        await self.check_directories()
        self.check_dependencies(settings)
        self.check_market_session()
        self.check_configuration(settings)
        self.check_credentials(settings)
        self.check_mt5(settings)
        self.check_database_url_and_offline_integrity(settings)
        self.check_wal_integrity_and_repair()
        from monika.application.diagnostics._doctor_runtime_probes import run_extended_offline_probes

        run_extended_offline_probes(self, settings)
        if self.live_probes:
            await self.check_database_migrations()
            await asyncio.gather(
                self.check_delivery_dead_letters(),
                self.check_price_data_integrity(),
                return_exceptions=True,
            )
            # Run StartupChecker separately so synchronous AST/MT5 probes do not starve DB timeouts
            await self.check_startup_checker_suite(settings)
        return self.diagnostics


__all__ = ["DiagnosticItem", "SystemDoctor"]
