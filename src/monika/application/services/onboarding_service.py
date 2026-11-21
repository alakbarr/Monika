# ==============================================================================
# File: application/services/onboarding_service.py
# ==============================================================================

"""Application facade for DB lifecycle, onboarding wizard, startup recovery, and sidecars."""

from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path
import subprocess
import sys
from typing import Any, AsyncGenerator, Callable, Dict, Optional

logger = logging.getLogger("TradingAgent.Application.OnboardingService")


class OnboardingService:
    """Encapsulates infrastructure DB lifecycle, MT5 probing, web/CLI setup, and sidecar startup."""

    @staticmethod
    def get_session() -> Any:
        from monika.infrastructure.database.db import get_session

        return get_session()

    @staticmethod
    async def get_db() -> AsyncGenerator[Any, None]:
        from monika.infrastructure.database.db import get_db

        async for session in get_db():
            yield session

    @staticmethod
    def get_async_session_factory() -> Any:
        from monika.infrastructure.database.db import AsyncSessionLocal

        return AsyncSessionLocal

    @staticmethod
    def get_write_session() -> Any:
        from monika.infrastructure.database.db import get_write_session

        return get_write_session()

    @staticmethod
    async def init_db() -> None:
        from monika.infrastructure.database.db import init_db

        await init_db()

    @staticmethod
    async def close_db() -> None:
        from monika.infrastructure.database.db import close_db

        await close_db()

    @staticmethod
    def get_database_models() -> Any:
        from monika.infrastructure.database import models

        return models

    @staticmethod
    def get_pty_bridge_manager() -> Any:
        from monika.infrastructure.sandboxes.pty_bridge import get_pty_bridge_manager

        return get_pty_bridge_manager()

    @staticmethod
    def get_database_module() -> Any:
        from monika.infrastructure.database import db

        return db

    @staticmethod
    async def run_dashboard_startup_recovery() -> None:
        """Non-blocking TurnJournal and RepairLedger recovery on API startup."""
        try:
            from monika.application.agent.harness.turn_journal import get_turn_journal
            from monika.infrastructure.database.repair_ledger import RepairLedger
            from monika.infrastructure.database.session_db_wal import SessionDbWal

            await asyncio.to_thread(get_turn_journal().recover_pending_journals)
            await asyncio.to_thread(lambda: RepairLedger(SessionDbWal()).run_all_repairs())
        except Exception as err:
            logger.warning("[OnboardingService] Startup journal/ledger recovery skipped: %s", err)

    @staticmethod
    def build_sqlite_url(db_file: Path) -> str:
        clean_path = str(db_file).replace("\\", "/")
        return f"sqlite+aiosqlite:///{clean_path}"

    @staticmethod
    async def test_database_connectivity(db_url: str) -> Optional[str]:
        """Verify async SQLAlchemy connectivity (`SELECT 1`). Returns None on success, else error text."""
        from sqlalchemy import text
        from sqlalchemy.ext.asyncio import create_async_engine

        engine = create_async_engine(db_url, echo=False)
        try:
            async with asyncio.timeout(5.0):
                async with engine.connect() as conn:
                    await conn.execute(text("SELECT 1"))
            return None
        except Exception as err:
            return str(err)
        finally:
            await engine.dispose()

    @staticmethod
    async def run_alembic_upgrade(repo_root: Optional[Path] = None) -> tuple[bool, str]:
        """Execute `python -m alembic upgrade head` asynchronously without blocking the event loop."""
        cwd = str(repo_root) if repo_root else None
        try:
            proc = await asyncio.create_subprocess_exec(
                sys.executable,
                "-m",
                "alembic",
                "upgrade",
                "head",
                cwd=cwd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            async with asyncio.timeout(60.0):
                stdout_b, stderr_b = await proc.communicate()
            out = (stdout_b or b"").decode("utf-8", errors="replace").strip()
            err = (stderr_b or b"").decode("utf-8", errors="replace").strip()
            if proc.returncode == 0:
                return True, out or "ok"
            return False, err or out or f"exit code {proc.returncode}"
        except Exception as exc:
            return False, str(exc)

    @staticmethod
    def run_alembic_upgrade_sync(repo_root: Optional[Path] = None) -> tuple[bool, str]:
        """Synchronous alembic upgrade helper for interactive CLI setup."""
        cwd = str(repo_root) if repo_root else None
        try:
            res = subprocess.run(
                [sys.executable, "-m", "alembic", "upgrade", "head"],
                cwd=cwd,
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
            )
            if res.returncode == 0:
                return True, (res.stdout or "ok").strip()
            return False, (res.stderr or res.stdout or f"exit {res.returncode}").strip()
        except Exception as exc:
            return False, str(exc)

    @staticmethod
    def probe_mt5_connection(account: str, password: str, server: str, path: str) -> Dict[str, Any]:
        """Probe MT5 terminal connectivity and return structured diagnostics."""
        try:
            from monika.infrastructure.brokers.mt5_compat import ensure_mt5_module

            mt5: Any = ensure_mt5_module()
        except Exception as err:
            return {"ok": False, "stage": "import", "error": str(err)}

        init_kwargs: Dict[str, Any] = {}
        if path and os.path.exists(path):
            init_kwargs["path"] = path

        if not mt5.initialize(**init_kwargs):
            return {"ok": False, "stage": "initialize", "error": str(mt5.last_error())}

        try:
            if account and password and server:
                try:
                    acc_num = int(account)
                except ValueError:
                    acc_num = 0
                if acc_num > 0:
                    authorized = mt5.login(login=acc_num, password=password, server=server)
                    if not authorized:
                        return {"ok": False, "stage": "login", "error": str(mt5.last_error())}

            acc_info = mt5.account_info()
            term_info = mt5.terminal_info()
            if acc_info is None:
                return {"ok": False, "stage": "account_info", "error": "terminal not logged in"}

            probe_sym = "EURUSD" if mt5.symbol_info("EURUSD") else ("XAUUSD" if mt5.symbol_info("XAUUSD") else None)
            spread_pts = None
            digits = None
            if probe_sym:
                s_info = mt5.symbol_info(probe_sym)
                if s_info:
                    spread_pts = getattr(s_info, "spread", None)
                    digits = getattr(s_info, "digits", None)

            return {
                "ok": True,
                "login": getattr(acc_info, "login", None),
                "server": getattr(acc_info, "server", None),
                "company": getattr(acc_info, "company", ""),
                "balance": getattr(acc_info, "balance", 0.0),
                "currency": getattr(acc_info, "currency", "USD"),
                "leverage": getattr(acc_info, "leverage", 100),
                "trade_allowed": bool(getattr(term_info, "trade_allowed", False)) if term_info else False,
                "probe_symbol": probe_sym,
                "probe_spread": spread_pts,
                "probe_digits": digits,
            }
        finally:
            mt5.shutdown()

    @staticmethod
    def detect_available_profiles() -> Dict[str, bool]:
        from monika.core.config.profile_applicator import ProfileApplicator
        from monika.infrastructure.auth import detect_subscription_provider_flags

        return ProfileApplicator.detect_available_providers(credential_probe=detect_subscription_provider_flags)

    @classmethod
    async def submit_web_setup(cls, data: Dict[str, Any], *, settings_path: str) -> Dict[str, Any]:
        """Persist Web Onboarding configuration safely through ConfigManagementService."""
        from monika.application.services.config_management_service import ConfigManagementService
        from monika.core.config.env_file_manager import EnvFileManager
        from monika.core.config.profile_applicator import ProfileApplicator
        from monika.core.paths import get_data_dir

        env_updates: Dict[str, str] = {}
        db_type = str(data.get("db_type", "sqlite") or "sqlite")
        if db_type == "sqlite":
            data_dir = get_data_dir()
            data_dir.mkdir(parents=True, exist_ok=True)
            db_url = cls.build_sqlite_url(data_dir / "monika.db")
        else:
            db_url = str(data.get("db_url") or "postgresql+asyncpg://postgres:postgres@localhost:5432/monika_trading")
        env_updates["DATABASE_URL"] = db_url

        gemini_keys = str(data.get("gemini_keys", "")).strip()
        if gemini_keys:
            env_updates["GEMINI_API_KEYS"] = gemini_keys
            first_key = [k.strip() for k in gemini_keys.split(",") if k.strip()][0]
            env_updates["GEMINI_API_KEY"] = first_key
            os.environ["GEMINI_API_KEYS"] = gemini_keys
            os.environ["GEMINI_API_KEY"] = first_key

        enable_9r = data.get("enable_9router", True)
        env_updates["ENABLE_9ROUTER"] = "true" if enable_9r else "false"

        for k, env_name in [
            ("openrouter_key", "OPENROUTER_API_KEY"),
            ("groq_key", "GROQ_API_KEY"),
            ("anthropic_key", "ANTHROPIC_API_KEY"),
            ("deepseek_key", "DEEPSEEK_API_KEY"),
        ]:
            val = str(data.get(k, "")).strip()
            if val:
                env_updates[env_name] = val
                os.environ[env_name] = val

        for k, env_name in [
            ("mt5_account", "MT5_ACCOUNT"),
            ("mt5_password", "MT5_PASSWORD"),
            ("mt5_server", "MT5_SERVER"),
        ]:
            val = str(data.get(k, "")).strip()
            if val:
                env_updates[env_name] = val

        mt5_pth = str(data.get("mt5_path", "")).strip()
        if mt5_pth:
            env_updates["MT5_PATH"] = mt5_pth.replace("\\", "/")

        await asyncio.to_thread(EnvFileManager.update_env_values, env_updates)

        profile = str(data.get("profile", "low_latency_cheap") or "low_latency_cheap")
        provs = cls.detect_available_profiles()
        await asyncio.to_thread(ProfileApplicator.apply_profile_to_settings, settings_path, profile, provs)

        trade_mode = str(data.get("trade_mode", "paper") or "paper").strip().lower()
        target_mode = "live" if trade_mode == "live" else "paper"
        force_override = bool(data.get("force_graduation_override", False))
        override_reason = str(data.get("override_reason") or "").strip() or None
        await ConfigManagementService.set_trading_mode(
            settings_path=settings_path,
            mode=target_mode,
            actor="web_setup_wizard",
            force_graduation_override=force_override,
            override_reason=override_reason,
        )

        try:
            await cls.init_db()
        except Exception as dberr:
            logger.warning("Database init warning during web setup: %s", dberr)

        return {"status": "ok", "message": "Konfigurasi Monika berhasil disimpan.", "profile": profile, "db": db_type}

    @staticmethod
    def configure_daemon_rate_limiters(settings: Dict[str, Any]) -> None:
        from monika.infrastructure.llm.rate_limiting.gemini_rate_limiter import configure_from_settings

        configure_from_settings(settings)

    @staticmethod
    def configure_alembic_logging() -> None:
        logging.getLogger("alembic").setLevel(logging.WARNING)

    @staticmethod
    async def ensure_daemon_sidecars(settings: Dict[str, Any]) -> None:
        try:
            from monika.infrastructure.auth.antigravity_bridge import (
                ensure_antigravity_bridge_running,
                is_antigravity_needed_in_settings,
            )

            if is_antigravity_needed_in_settings(settings):
                logger.info("[Antigravity] Ensuring local Antigravity ACP Bridge is running...")
                await asyncio.to_thread(ensure_antigravity_bridge_running)
        except Exception as exc:
            logger.warning("[Antigravity] Notice while checking Antigravity Bridge: %s", exc)

        try:
            from monika.core.config.settings import get_timesfm_config
            from monika.infrastructure.ml.timesfm_engine import ensure_timesfm_sidecar_running

            tfm_cfg = get_timesfm_config(settings)
            if tfm_cfg.get("enabled", True) and tfm_cfg.get("mode", "sidecar") == "sidecar":
                logger.info("[TimesFM] Ensuring TimesFM 3.0 Sidecar is running...")
                await asyncio.to_thread(
                    ensure_timesfm_sidecar_running,
                    sidecar_url=str(tfm_cfg.get("sidecar_url", "http://127.0.0.1:8002")),
                    device=str(tfm_cfg.get("device", "cpu")),
                    model_id=str(tfm_cfg.get("model_id", "google/timesfm-3.0-pytorch")),
                )
        except Exception as exc:
            logger.warning("[TimesFM] Notice while checking TimesFM Sidecar: %s", exc)

    @staticmethod
    async def run_mcp_stdio(settings: Dict[str, Any]) -> None:
        from monika.application.bootstrap import ensure_infra_ports_registered
        from monika.infrastructure.mcp.dispatcher import MonikaMcpDispatcher

        ensure_infra_ports_registered(settings)
        dispatcher = MonikaMcpDispatcher(settings=settings)
        await dispatcher.run_stdio()

    @staticmethod
    def get_mcp_dispatcher_class() -> Any:
        from monika.infrastructure.mcp.dispatcher import MonikaMcpDispatcher

        return MonikaMcpDispatcher

    @staticmethod
    def create_telegram_notifier() -> Any:
        from monika.infrastructure.notifications.telegram_notifier import AgentNotifier

        return AgentNotifier()

    @staticmethod
    def build_trading_agent(*, settings: Dict[str, Any], dry_run: bool, container: Any) -> Any:
        from monika.application.main import TradingAgent

        return TradingAgent(settings=settings, dry_run=dry_run, container=container)

    @staticmethod
    async def run_startup_checks(settings: Dict[str, Any]) -> bool:
        from monika.application.agent.startup_checks import run_startup_checks

        return bool(await run_startup_checks(settings))
