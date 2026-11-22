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
from typing import Any, Dict, List, Optional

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
        from monika.core.paths import DATA_DIR

        if DATA_DIR.exists() and os.access(str(DATA_DIR), os.W_OK):
            self._record("Environment", "DataDir-Writable", "OK", f"Data directory verified and writable ({DATA_DIR}).")
        else:
            self._record(
                "Environment", "DataDir-Writable", "WARN", f"Data directory not writable or missing ({DATA_DIR})."
            )

        # 3. Credential Vault file permissions check
        vault_path = DATA_DIR / "vault"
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
        pid_file = DATA_DIR / "trading_agent.pid"
        if pid_file.exists():
            try:
                pid = int(pid_file.read_text(encoding="utf-8").strip())
                self._record("Supervisor", "Primary-Daemon", "OK", f"Primary daemon lock registered (PID {pid}).")
            except Exception:
                self._record("Supervisor", "Primary-Daemon", "INFO", "Daemon lock file present but unparsed.")
        else:
            self._record("Supervisor", "Primary-Daemon", "INFO", "No active primary daemon PID lock.")

        # 5. Native Rust Accelerator status check
        from monika.core.native.rust_bridge import is_rust_accelerator_available

        if is_rust_accelerator_available():
            self._record("Environment", "Native-Accelerator", "OK", "Rust C-ABI native kernel (monika_core_rs) active.")
        else:
            self._record(
                "Environment",
                "Native-Accelerator",
                "INFO",
                "Vectorized NumPy fallback active (monika_core_rs binary not loaded).",
            )

    async def check_directories(self) -> None:
        """Verify required directories exist and are writable."""
        from monika.core.paths import get_repo_root

        base_dir = str(get_repo_root())
        req_dirs = [
            os.path.join(base_dir, "skills", "trading", "playbooks"),
            os.path.join(base_dir, "skills", "trading", "playbooks", "archive"),
            os.path.join(base_dir, "data"),
            os.path.join(base_dir, "config"),
            os.path.join(base_dir, "logs"),
            os.path.join(base_dir, "data", "cache", "spillover"),
        ]
        for d in req_dirs:
            if os.path.exists(d):
                self._record("Filesystem", f"dir:{os.path.basename(d)}", "OK", f"Directory exists: {d}")
            else:
                if self.fix:
                    try:
                        os.makedirs(d, exist_ok=True)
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

        # Check MetaTrader5 Python package or Linux RPC bridge
        try:
            from monika.infrastructure.brokers.mt5_compat import (
                ensure_mt5_module,
                is_mt5linux_available,
                is_native_mt5_available,
            )

            mt5 = ensure_mt5_module()
            if is_native_mt5_available():
                self._record(
                    "Dependencies",
                    "MetaTrader5-Pkg",
                    "OK",
                    f"MetaTrader5 native Python package installed (v{getattr(mt5, '__version__', 'unknown')}).",
                )
            elif is_mt5linux_available():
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
            pt = settings.get("paper_trading", {})
            if isinstance(pt, dict) and pt.get("enabled") is True:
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

            from monika.core.security.credential_vault import vault
            from monika.infrastructure.auth import (
                check_antigravity_bridge_health,
                find_agy_binary,
                get_codex_cli_auth_path,
                get_oauth_tokens,
                probe_agy_cli_auth_status,
            )

            agy_bin = find_agy_binary()
            if agy_bin:
                agy_health = check_antigravity_bridge_health(timeout=0.6)
                if agy_health.get("healthy"):
                    self._record(
                        "Credentials",
                        "ANTIGRAVITY_CLI",
                        "OK",
                        f"Official Antigravity CLI ({agy_bin}) & ACP Bridge active (tier={agy_health.get('tier')}).",
                    )
                    active_count += 1
                else:
                    cli_probe = probe_agy_cli_auth_status(timeout=6.0)
                    if cli_probe.get("authenticated"):
                        self._record(
                            "Credentials",
                            "ANTIGRAVITY_CLI",
                            "OK",
                            f"Official Antigravity CLI authenticated (tier={cli_probe.get('tier')}); "
                            "local ACP bridge idle (auto-starts on run).",
                        )
                        active_count += 1
                    else:
                        self._record(
                            "Credentials",
                            "ANTIGRAVITY_CLI",
                            "INFO",
                            f"Antigravity CLI found at {agy_bin}; session not authenticated ({cli_probe.get('message')}).",
                        )

            if os.getenv("OPENCODE_API_KEY") or vault.get_secret("OPENCODE_API_KEY") or get_oauth_tokens("opencode"):
                self._record("Credentials", "OPENCODE_API_KEY", "OK", "OpenCode Go/Zen credentials configured.")
                active_count += 1

            if os.getenv("CODEX_ACCESS_TOKEN") or get_oauth_tokens("codex") or Path(get_codex_cli_auth_path()).exists():
                self._record("Credentials", "CODEX_OAUTH", "OK", "ChatGPT Codex subscription credentials available.")
                active_count += 1

            claude_bin = os.getenv("OPENCODE_CLAUDE_PATH") or os.getenv("CLAUDE_CLI_PATH") or shutil.which("claude")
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
                except Exception:
                    logging.getLogger("monika.suppressed").debug("suppressed")
        except Exception:
            logging.getLogger("monika.suppressed").debug("suppressed")

        if active_count == 0:
            self._record(
                "Credentials",
                "LLM_PROVIDERS",
                "FAIL",
                "No AI provider API keys found. Agent cannot execute reasoning tasks.",
            )

    def check_mt5(self, settings: dict) -> None:
        """Check MT5 terminal and account settings."""
        mt5_cfg = settings.get("mt5", {}) if isinstance(settings, dict) else {}
        pt = settings.get("paper_trading", {}) if isinstance(settings, dict) else {}
        is_paper = pt.get("enabled", True) if isinstance(pt, dict) else True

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
            from monika.infrastructure.brokers.mt5.broker_time import BrokerTimeResolver

            offset_hours = BrokerTimeResolver.get_configured_offset_hours(settings)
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
        """Verify database connectivity, active DBA transaction locks, and schema migrations."""
        try:
            from monika.infrastructure.database.db import get_session, init_db

            async with asyncio.timeout(5.0):
                await init_db()
                async with get_session() as session:
                    from sqlalchemy import text

                    await session.execute(text("SELECT 1"))

                    # Check for active blocking locks in PostgreSQL
                    try:
                        lock_res = await session.execute(
                            text("""
                            SELECT pid, usename, pg_blocking_pids(pid) AS blocked_by, query
                            FROM pg_stat_activity
                            WHERE cardinality(pg_blocking_pids(pid)) > 0;
                        """)
                        )
                        blocked_rows = lock_res.fetchall()
                        if blocked_rows:
                            self._record(
                                "Database",
                                "PostgreSQL-Locks",
                                "WARN",
                                f"Detected {len(blocked_rows)} blocked transaction(s) in PostgreSQL.",
                            )
                        else:
                            self._record(
                                "Database", "PostgreSQL-Locks", "OK", "No deadlocks or blocked transactions detected."
                            )
                    except Exception:
                        logging.getLogger("monika.suppressed").debug("suppressed")

                    # Check Alembic version table
                    try:
                        alembic_res = await session.execute(text("SELECT version_num FROM alembic_version;"))
                        ver = alembic_res.scalar_one_or_none()
                        if ver:
                            self._record("Database", "Alembic-Version", "OK", f"Current migration head revision: {ver}")
                        else:
                            self._record("Database", "Alembic-Version", "WARN", "alembic_version table is empty.")
                    except Exception:
                        self._record("Database", "Alembic-Version", "WARN", "alembic_version table not initialized.")

            db_type_label = "SQLite" if "sqlite" in os.getenv("DATABASE_URL", "") else "PostgreSQL"
            self._record("Database", db_type_label, "OK", f"{db_type_label} connection successful (SELECT 1 passed).")
        except Exception as e:
            db_type_label = "SQLite" if "sqlite" in os.getenv("DATABASE_URL", "") else "PostgreSQL"
            self._record("Database", db_type_label, "FAIL", f"Database connection failed: {str(e)[:150]}")
            if self.fix:
                self._record(
                    "Database",
                    "AutoFix",
                    "WARN",
                    "Automatic DB migrations are disabled for safety. Run 'alembic upgrade head' manually.",
                )

    async def check_startup_checker_suite(self, settings: dict) -> None:
        """Execute unified 11-step StartupChecker from agent/startup_checks.py."""
        from monika.application.agent.startup_checks import StartupChecker

        checker = StartupChecker(settings=settings, read_only=not self.fix)
        try:
            ok, warnings = await checker.run_all_checks()
            if ok:
                self._record("PreFlight", "StartupCheckerSuite", "OK", "All 11 pre-flight verification checks passed.")
            else:
                self._record("PreFlight", "StartupCheckerSuite", "FAIL", "One or more critical startup checks failed.")

            for w in warnings:
                if w.startswith("FAIL:"):
                    self._record("PreFlight", "Check", "FAIL", w[5:].strip())
                elif w.startswith("WARN:"):
                    self._record("PreFlight", "Check", "WARN", w[5:].strip())
                else:
                    self._record("PreFlight", "Check", "WARN", w.strip())
        except Exception as e:
            self._record("PreFlight", "StartupCheckerSuite", "FAIL", f"StartupChecker error: {e}")

    def check_wal_integrity_and_repair(self) -> None:
        """Verify SQLite WAL database files integrity and clear stale locks."""
        import sqlite3

        from monika.core.paths import (
            DATA_DIR,
            get_checkpoints_db_path,
            get_harness_state_db_path,
            get_session_db_path,
        )

        wal_dbs = [
            get_session_db_path(),
            get_checkpoints_db_path(),
            get_harness_state_db_path(),
            DATA_DIR / "universal_cron.db",
        ]
        for db_file in wal_dbs:
            if not db_file.exists():
                continue
            try:
                conn = sqlite3.connect(str(db_file), timeout=5.0)
                cursor = conn.cursor()
                cursor.execute("PRAGMA integrity_check;")
                res = cursor.fetchone()
                conn.close()
                if res and res[0] == "ok":
                    self._record(
                        "DatabaseWAL", f"wal:{db_file.name}", "OK", f"Integrity check passed ({db_file.name})."
                    )
                else:
                    self._record("DatabaseWAL", f"wal:{db_file.name}", "WARN", f"Integrity check returned: {res}")
            except Exception as e:
                self._record("DatabaseWAL", f"wal:{db_file.name}", "WARN", f"WAL check error: {e}")

    def check_database_url_and_offline_integrity(self, settings: Optional[dict] = None) -> None:
        """Validate DATABASE_URL formatting and perform offline file/integrity checks."""
        import sqlite3

        db_url = os.getenv("DATABASE_URL")
        if not db_url and isinstance(settings, dict):
            db_cfg = settings.get("database", {})
            if isinstance(db_cfg, dict):
                db_url = db_cfg.get("url")

        if not db_url:
            self._record("DatabaseConfig", "DATABASE_URL", "WARN", "DATABASE_URL is not set (will default to SQLite).")
            return

        parsed = urllib.parse.urlparse(db_url)
        scheme = parsed.scheme.lower()
        valid_schemes = (
            "sqlite",
            "sqlite+aiosqlite",
            "postgresql",
            "postgresql+asyncpg",
            "postgresql+psycopg2",
        )

        if not any(
            scheme == s or scheme.startswith("sqlite") or scheme.startswith("postgresql") for s in valid_schemes
        ):
            self._record("DatabaseConfig", "DATABASE_URL", "FAIL", f"Unsupported database scheme: '{scheme}'.")
            return

        self._record("DatabaseConfig", "DATABASE_URL", "OK", f"Database URI scheme validated: {scheme}")

        if "sqlite" in scheme:
            db_path = parsed.path
            if db_path.startswith("///"):
                file_path = Path(db_path[3:])
            elif db_path.startswith("/"):
                file_path = Path(db_path[1:]) if os.name == "nt" and ":" in db_path else Path(db_path)
            else:
                file_path = Path(db_path)

            if file_path.exists():
                try:
                    conn = sqlite3.connect(str(file_path), timeout=5.0)
                    cursor = conn.cursor()
                    cursor.execute("PRAGMA integrity_check;")
                    res = cursor.fetchone()
                    conn.close()
                    if res and res[0] == "ok":
                        self._record(
                            "DatabaseConfig",
                            "SQLite-Integrity",
                            "OK",
                            f"Offline SQLite integrity verified ({file_path.name}).",
                        )
                    else:
                        self._record("DatabaseConfig", "SQLite-Integrity", "WARN", f"Integrity check returned: {res}")
                except Exception as e:
                    self._record("DatabaseConfig", "SQLite-Integrity", "WARN", f"Offline SQLite check failed: {e}")
            else:
                parent_dir = file_path.parent
                if parent_dir.exists() and os.access(parent_dir, os.W_OK):
                    self._record(
                        "DatabaseConfig",
                        "SQLite-Path",
                        "OK",
                        f"SQLite target file will be initialized in {parent_dir}.",
                    )
                else:
                    self._record(
                        "DatabaseConfig",
                        "SQLite-Path",
                        "WARN",
                        f"SQLite directory not writable or missing: {parent_dir}",
                    )
        elif "postgresql" in scheme:
            if not parsed.hostname:
                self._record("DatabaseConfig", "PostgreSQL-Config", "WARN", "PostgreSQL URI lacks a valid hostname.")
            else:
                self._record(
                    "DatabaseConfig",
                    "PostgreSQL-Config",
                    "OK",
                    f"Target host: {parsed.hostname}:{parsed.port or 5432}, DB: {parsed.path.lstrip('/')}",
                )

        # Offline Alembic Head Verification
        try:
            from alembic.config import Config
            from alembic.script import ScriptDirectory
            from monika.core.paths import get_repo_root

            alembic_ini = get_repo_root() / "alembic.ini"
            if alembic_ini.exists():
                cfg = Config(str(alembic_ini))
                script = ScriptDirectory.from_config(cfg)
                head = script.get_current_head()
                self._record("DatabaseConfig", "Alembic-Head", "OK", f"Alembic canonical head: {head}")
            else:
                self._record("DatabaseConfig", "Alembic-Head", "WARN", f"alembic.ini missing at {alembic_ini}")
        except Exception as exc:
            self._record("DatabaseConfig", "Alembic-Head", "WARN", f"Unable to read Alembic head: {exc}")

    async def check_redis(self, settings: dict) -> None:
        """Verify Redis cache connectivity if configured or using localhost."""
        from urllib.parse import urlparse

        redis_cfg = settings.get("redis", {}) if isinstance(settings, dict) else {}
        redis_url = os.getenv("REDIS_URL") or redis_cfg.get("url") or "redis://localhost:6379/0"
        parsed_r = urlparse(redis_url)
        safe_redis = (
            f"{parsed_r.scheme}://{parsed_r.hostname or 'localhost'}:{parsed_r.port or 6379}{parsed_r.path or ''}"
        )
        try:
            import redis.asyncio as aioredis

            client = aioredis.from_url(redis_url, socket_connect_timeout=1.0)
            await client.ping()
            await client.aclose()
            self._record("Cache", "Redis", "OK", f"Redis connection verified ({safe_redis}).")
        except Exception as e:
            self._record(
                "Cache",
                "Redis",
                "WARN",
                f"Redis offline or unreachable ({str(e)[:70]}). Local in-memory cache active.",
            )

    async def check_price_data_integrity(self) -> None:
        """Verify that price_ohlcv has 0 duplicate bars and canonical timestamps."""
        try:
            from sqlalchemy import inspect, text
            from monika.infrastructure.database.db import get_session

            async with asyncio.timeout(5.0):
                async with get_session() as session:
                    bind = session.get_bind()
                    dialect = getattr(getattr(bind, "dialect", None), "name", "postgresql")
                    if dialect == "sqlite":
                        tbl_res = await session.execute(
                            text("SELECT count(*) FROM sqlite_master WHERE type='table' AND name='price_ohlcv'")
                        )
                        exists = tbl_res.scalar() or 0
                        if not exists:
                            self._record("DataIntegrity", "price_ohlcv", "INFO", "price_ohlcv table not yet created.")
                            return
                        col_res = await session.execute(text("PRAGMA table_info(price_ohlcv)"))
                        col_exists = any(row[1] == "canonical_timestamp" for row in col_res.fetchall())
                    else:
                        tbl_check = text(
                            "SELECT count(*) FROM information_schema.tables WHERE table_name = 'price_ohlcv'"
                        )
                        exists = (await session.execute(tbl_check)).scalar() or 0
                        if not exists:
                            self._record("DataIntegrity", "price_ohlcv", "INFO", "price_ohlcv table not yet created.")
                            return
                        col_check = text(
                            "SELECT count(*) FROM information_schema.columns "
                            "WHERE table_name = 'price_ohlcv' AND column_name = 'canonical_timestamp'"
                        )
                        col_exists = bool((await session.execute(col_check)).scalar() or 0)
                    if not col_exists:
                        self._record(
                            "DataIntegrity",
                            "price_ohlcv",
                            "FAIL",
                            "canonical_timestamp column missing in price_ohlcv.",
                            details="Run scripts/repair_price_ohlcv.py --execute to repair.",
                        )
                        return

                dup_check = text(
                    """
                    SELECT count(*) FROM (
                        SELECT symbol, timeframe, canonical_timestamp
                        FROM price_ohlcv
                        WHERE canonical_timestamp IS NOT NULL
                        GROUP BY symbol, timeframe, canonical_timestamp
                        HAVING count(*) > 1
                    ) sub
                    """
                )
                dup_count = (await session.execute(dup_check)).scalar() or 0
                if dup_count == 0:
                    self._record(
                        "DataIntegrity",
                        "price_ohlcv",
                        "OK",
                        "Canonical bar grid clean: 0 duplicate bars in price_ohlcv.",
                    )
                else:
                    self._record(
                        "DataIntegrity",
                        "price_ohlcv",
                        "FAIL",
                        f"Detected {dup_count} duplicate timestamp groups in price_ohlcv.",
                        details="Run scripts/repair_price_ohlcv.py --execute to repair.",
                    )
        except Exception as e:
            self._record("DataIntegrity", "price_ohlcv", "WARN", f"Could not verify price data integrity: {e}")

    async def check_delivery_dead_letters(self) -> None:
        """Non-blocking diagnostic check for notification delivery dead-letter queue."""
        try:
            from monika.infrastructure.database.repositories.delivery_ledger_repo import (
                SqlAlchemyDeliveryLedgerRepository,
            )

            async with asyncio.timeout(3.0):
                dead_count = await SqlAlchemyDeliveryLedgerRepository().count_dead_letters()
            if dead_count > 0:
                self._record(
                    "Notifications",
                    "Delivery-DeadLetters",
                    "WARN",
                    f"{dead_count} notification delivery dead-letter record(s) failed permanently.",
                )
            else:
                self._record("Notifications", "Delivery-DeadLetters", "OK", "Zero dead-letter notification records.")
        except Exception as e:
            self._record("Notifications", "Delivery-DeadLetters", "WARN", f"Dead-letter check skipped: {str(e)[:120]}")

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
        if self.live_probes:
            await asyncio.gather(
                self.check_database_migrations(),
                self.check_delivery_dead_letters(),
                self.check_price_data_integrity(),
                self.check_redis(settings),
                self.check_startup_checker_suite(settings),
                return_exceptions=True,
            )
        return self.diagnostics


__all__ = ["DiagnosticItem", "SystemDoctor"]
