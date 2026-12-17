# ==============================================================================
# File: application/services/cli_runtime_service.py
# ==============================================================================

"""Application runtime facade for CLI commands, TUI dashboard data sync, and setup wizard."""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from monika.core.container import (
    resolve_port,
    resolve_shared_risk_gate,
)
from monika.domain.ports.service_operator_store_port import ServiceCliStorePort, ServiceOperatorStorePort

logger = logging.getLogger("TradingAgent.Application.CliRuntimeService")


def _cli_store() -> ServiceCliStorePort:
    return resolve_port("service_cli_store", ServiceCliStorePort)


def _op_store() -> ServiceOperatorStorePort:
    return resolve_port("service_operator_store", ServiceOperatorStorePort)


class CliRuntimeService:
    """Encapsulates DB, benchmark, auth, and runtime queries for CLI & TUI interfaces."""

    @staticmethod
    async def create_db_backup(settings: Dict[str, Any], *, force: bool = True) -> Dict[str, Any]:
        return dict(await _cli_store().create_db_backup(settings, force=force))

    @staticmethod
    async def log_activity(category: str, description: str, actor: str = "cli_operator") -> None:
        store = _op_store()
        await store.init_storage()
        await store.log_activity(category=category, description=description, actor=actor, commit=True)

    @staticmethod
    async def inject_tui_steer(message: str, mode: str) -> None:
        await _cli_store().inject_tui_steer(message=message, mode=mode)

    @staticmethod
    async def get_cli_sessions(*, source: str = "all", limit: int = 20) -> List[Dict[str, Any]]:
        from monika.application.services.session_history_service import SessionHistoryService

        await _op_store().init_storage()
        src_filter = None if source in ("", "all") else source
        return await SessionHistoryService.list_sessions(source=src_filter, limit=limit)

    @staticmethod
    async def get_cli_logs(
        *,
        lines: int = 50,
        category: Optional[str] = None,
        severity: Optional[str] = None,
        after_id: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        return [
            dict(row)
            for row in await _cli_store().list_cli_activity_logs(
                lines=lines,
                category=category,
                severity=severity,
                after_id=after_id,
            )
        ]

    @staticmethod
    async def get_tui_active_sessions_summary(limit: int = 5) -> List[Dict[str, Any]]:
        return [dict(row) for row in await _cli_store().list_tui_active_sessions_summary(limit=limit)]

    @staticmethod
    async def get_daemon_status_snapshot() -> Dict[str, Any]:
        from monika.application.services.portfolio_service import PortfolioService

        op_store = _op_store()
        cli_store = _cli_store()
        await op_store.init_storage()
        async with op_store.open_tx() as session:
            raw = await cli_store.get_daemon_status_raw(tx=session)
            open_real = list(await PortfolioService.get_open_positions(session, is_paper=False))
            open_paper = list(await PortfolioService.get_open_positions(session, is_paper=True))
            return {
                "cfg_map": raw.get("cfg_map") or {},
                "open_real": open_real,
                "open_paper": open_paper,
                "current_equity": raw.get("current_equity"),
                "daily_pnl": raw.get("daily_pnl"),
            }

    @staticmethod
    async def get_tui_db_snapshot(settings: Dict[str, Any]) -> Dict[str, Any]:
        op_store = _op_store()
        cli_store = _cli_store()
        async with op_store.open_tx() as session:
            res_data: Dict[str, Any] = dict(await cli_store.fetch_tui_db_snapshot_data(tx=session))
            try:
                gate = resolve_shared_risk_gate(settings)
                res_data["scorecard"] = await gate.get_current_scorecard(session)
            except Exception as sc_err:
                logger.debug("[CliRuntimeService] Scorecard DB fetch note: %s", sc_err)
                res_data["scorecard"] = []
        return res_data

    @staticmethod
    def get_context_tracker_summary() -> Optional[Dict[str, Any]]:
        summary = _cli_store().get_context_tracker_summary()
        return dict(summary) if isinstance(summary, dict) else None

    @staticmethod
    async def get_latest_benchmark_results(run_id: Optional[int] = None) -> Dict[str, Any]:
        return dict(await _cli_store().get_latest_benchmark_results(run_id=run_id))

    @staticmethod
    async def get_benchmark_runs(limit: int = 15) -> List[Dict[str, Any]]:
        return [dict(item) for item in await _cli_store().list_benchmark_runs(limit=limit)]

    @staticmethod
    def get_auth_module() -> Any:
        return _cli_store().get_auth_provider()

    @staticmethod
    def get_telegram_notifier_class() -> Any:
        from monika.domain.ports.notification_port import NotificationPort

        return resolve_port("notification_port", NotificationPort).get_notifier_factory()

    @staticmethod
    async def check_paper_graduation(settings_updates: Dict[str, Any]) -> tuple[bool, str]:
        from monika.application.services.config_management_service import ConfigManagementService

        op_store = _op_store()
        await op_store.init_storage()
        async with op_store.open_tx() as session:
            status_obj = await ConfigManagementService.check_paper_graduation(session, settings_updates)
            return bool(status_obj.passed), str(status_obj.reason)

    @staticmethod
    async def pause_trading(*, reason: str, actor: str = "tui_operator") -> None:
        from monika.application.services.trading_service import TradingService

        async with _op_store().open_tx() as session:
            await TradingService.pause_trading(session, reason=reason, actor=actor)

    @staticmethod
    async def emergency_kill(*, reason: str, actor: str = "tui_operator") -> None:
        from monika.application.services.trading_service import TradingService

        async with _op_store().open_tx() as session:
            await TradingService.emergency_kill(session, reason=reason, actor=actor)

    @staticmethod
    async def resume_trading(*, actor: str = "tui_operator") -> None:
        from monika.application.services.trading_service import TradingService

        op_store = _op_store()
        await op_store.init_storage()
        async with op_store.open_tx() as session:
            await TradingService.resume_trading(session, actor=actor)
