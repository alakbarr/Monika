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
from typing import Any, AsyncGenerator, Dict, Optional

from monika.application.bootstrap import ensure_infra_ports_registered, resolve_port
from monika.domain.ports.service_operator_store_port import ServiceOperatorStorePort

logger = logging.getLogger("TradingAgent.Application.OnboardingService")


def _operator_store() -> ServiceOperatorStorePort:
    return resolve_port("service_operator_store", ServiceOperatorStorePort)


class OnboardingService:
    """Encapsulates storage lifecycle, broker probing, web/CLI setup, and sidecar startup."""

    @staticmethod
    def get_session() -> Any:
        return _operator_store().open_tx()

    @staticmethod
    async def get_db() -> AsyncGenerator[Any, None]:
        async for session in _operator_store().stream_db_dependency():
            yield session

    @staticmethod
    def get_async_session_factory() -> Any:
        return _operator_store().get_tx_factory()

    @staticmethod
    def get_write_session() -> Any:
        return _operator_store().open_write_tx()

    @staticmethod
    async def init_db() -> None:
        await _operator_store().init_storage()

    @staticmethod
    async def close_db() -> None:
        await _operator_store().close_storage()

    @staticmethod
    def get_database_models() -> Any:
        return _operator_store().get_storage_models()

    @staticmethod
    def get_pty_bridge_manager() -> Any:
        return _operator_store().get_pty_manager()

    @staticmethod
    def get_database_module() -> Any:
        return _operator_store().get_storage_backend()

    @staticmethod
    async def warm_startup_caches() -> None:
        """Warm in-memory agent memory and skill consumer caches non-destructively at startup."""
        try:
            from monika.application.services.agent_memory_service import AgentMemoryService

            await AgentMemoryService.warm_cache()
        except Exception as err:
            logger.warning("[OnboardingService] AgentMemoryService cache warmup skipped: %s", err)
        try:
            from monika.application.services.skill_workspace_service import SkillWorkspaceService

            await SkillWorkspaceService.hydrate_consumer_cache()
        except Exception as err:
            logger.warning("[OnboardingService] SkillWorkspaceService cache hydration skipped: %s", err)

    @staticmethod
    async def run_dashboard_startup_recovery() -> None:
        """Non-blocking TurnJournal, RepairLedger, and runtime cache hydration on API startup."""
        try:
            from monika.application.agent.harness.turn_journal import get_turn_journal

            store = _operator_store()
            await asyncio.to_thread(get_turn_journal().recover_pending_journals)
            await asyncio.to_thread(store.run_storage_repair_ledger)
        except Exception as err:
            logger.warning("[OnboardingService] Startup journal/ledger recovery skipped: %s", err)
        await OnboardingService.warm_startup_caches()

    @staticmethod
    def build_sqlite_url(db_file: Path) -> str:
        clean_path = str(db_file).replace("\\", "/")
        return f"sqlite+aiosqlite:///{clean_path}"

    @staticmethod
    async def test_database_connectivity(db_url: str) -> Optional[str]:
        """Verify async storage connectivity (`SELECT 1`). Returns None on success, else error text."""
        return await _operator_store().test_database_connectivity(db_url)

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
                encoding="utf-8",
                errors="replace",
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
        return dict(_operator_store().probe_broker_terminal_connection(account, password, server, path))

    @staticmethod
    def detect_available_profiles() -> Dict[str, bool]:
        from monika.core.config.profile_applicator import ProfileApplicator

        store = _operator_store()
        return ProfileApplicator.detect_available_providers(credential_probe=store.detect_subscription_provider_flags)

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
        _operator_store().configure_llm_rate_limiters(settings)

    @staticmethod
    def configure_alembic_logging() -> None:
        logging.getLogger("alembic").setLevel(logging.WARNING)

    @staticmethod
    async def ensure_daemon_sidecars(settings: Dict[str, Any]) -> None:
        await _operator_store().ensure_runtime_sidecars(settings)

    @staticmethod
    async def run_mcp_stdio(settings: Dict[str, Any]) -> None:
        ensure_infra_ports_registered(settings)
        await _operator_store().run_mcp_stdio(settings)

    @staticmethod
    def get_mcp_dispatcher_class() -> Any:
        return _operator_store().get_mcp_dispatcher_factory()

    @staticmethod
    def create_telegram_notifier() -> Any:
        from monika.domain.ports.notification_port import NotificationPort

        return resolve_port("notification_port", NotificationPort).create_notifier()

    @staticmethod
    def build_trading_agent(*, settings: Dict[str, Any], dry_run: bool, container: Any) -> Any:
        from monika.application.main import TradingAgent

        return TradingAgent(settings=settings, dry_run=dry_run, container=container)

    @staticmethod
    async def run_startup_checks(settings: Dict[str, Any]) -> bool:
        from monika.application.agent.startup_checks import run_startup_checks

        return bool(await run_startup_checks(settings))
