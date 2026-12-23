# ==============================================================================
# File: application/agent/chat/action_execution.py
# ==============================================================================

"""
Trade action execution, order dispatcher, and database mutation execution.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, AsyncContextManager

from monika.application.agent.chat._action_execution_helpers import ACTION_DISPATCH_TABLE
from monika.application.agent.chat.base import _ChatAgentBase, _get_chat_runtime, _get_chat_store, logger
from monika.application.agent.chat.pending_actions import PendingAction


def get_session() -> AsyncContextManager[Any]:
    """Open a managed persistence transaction via AgentChatStorePort."""
    return _get_chat_store().open_tx()


class ActionExecutionComponent(_ChatAgentBase):
    """Mixin handling action execution and database mutations."""

    async def _execute_action(self, action: PendingAction) -> str:
        """Meneruskan aksi yang dikonfirmasi ke ExecutionService."""
        from monika.core.container import resolve_shared_execution_service

        svc = getattr(self, "execution_service", None) or resolve_shared_execution_service(settings=self.settings)
        params = action.params

        handler = ACTION_DISPATCH_TABLE.get(action.action_type)
        if handler is not None:
            from monika.application.agent.chat import action_execution as ae_mod

            return await handler(ae_mod, self, svc, params)
        if action.action_type == "db_mutation":
            return await self._execute_db_mutation(params)
        if action.action_type == "activate_strategy_profile":
            return await self._execute_activate_strategy_profile(params)
        if action.action_type == "rollback_strategy_profile":
            return await self._execute_rollback_strategy_profile()
        return f"Unknown action type: {action.action_type}"

    async def _execute_activate_strategy_profile(self, params: dict[str, Any]) -> str:
        """Verify HMAC, check FR-5.3 graduation, apply profile, seed EvidenceStore & DecayMonitor, and reload."""
        if not getattr(self, "is_admin", False):
            return "[GAGAL] Akses Ditolak: Aktivasi profil strategi hanya diizinkan untuk Admin."
        profile_id = str(params.get("profile_id") or "").strip()
        if not profile_id:
            return "[GAGAL] Parameter 'profile_id' wajib diisi."

        from monika.application.analysis.strategies.decay_monitor import StrategyDecayMonitor
        from monika.application.services.config_management_service import ConfigManagementService
        from monika.core.config.custom_strategy_profiles import (
            load_custom_profiles,
            verify_profile_certification_signature,
        )
        from monika.core.config.settings import load_settings
        from monika.core.config.strategy_profiles import StrategyProfileService
        from monika.core.config.trading_mode import resolve_trading_mode
        from monika.domain.ports.risk_ports import get_default_evidence_store
        from monika.domain.risk._approval_models import _resolve_mandate_secret

        try:
            spec = StrategyProfileService.get_profile(profile_id)
        except Exception as exc:
            return f"[GAGAL] Profil strategi '{profile_id}' tidak ditemukan: {exc}"

        cert_ok = True
        if getattr(spec, "is_custom", False):
            custom_spec = load_custom_profiles().get(spec.profile_id)
            if custom_spec is None:
                return f"[GAGAL] Spesifikasi profil kustom '{spec.profile_id}' tidak ditemukan."
            active_sec, prev_sec, _ = _resolve_mandate_secret()
            cert_ok, cert_msg = verify_profile_certification_signature(
                custom_spec, active_secret=active_sec, previous_secret=prev_sec
            )
            if not cert_ok:
                return f"[GAGAL] Verifikasi sertifikasi HMAC profil '{spec.profile_id}' ditolak: {cert_msg}"

        is_currently_live = not resolve_trading_mode(self.settings).is_paper
        grad_passed = False
        if is_currently_live:
            async with get_session() as session:
                grad_passed = bool(
                    (await ConfigManagementService.check_paper_graduation(session, self.settings)).passed
                )

        written = StrategyProfileService.apply_profile(
            spec.profile_id,
            preserve_paper_trading=True,
            preserve_live_if_graduated=True,
            account_fr53_graduated=grad_passed,
            certification_verified=cert_ok,
            publish_reload=True,
        )
        live_certified = bool(is_currently_live and grad_passed)
        decay_mon, ev_store = StrategyDecayMonitor.get_instance(), get_default_evidence_store()
        default_sym = spec.asset_universe[0] if spec.asset_universe else "XAUUSD"
        for sid in spec.custom_strategy_ids:
            decay_mon.seed_certified_strategy(sid, live_certified=live_certified, is_paper=not live_certified)
            if ev_store is not None and hasattr(ev_store, "record_evidence"):
                ev_store.record_evidence(
                    strategy_id=sid,
                    symbol=default_sym,
                    timeframe="H1",
                    data_window_end=datetime.now(timezone.utc),
                    gross_return=float(params.get("gross_return", 0.15)),
                    total_trades=int(params.get("total_trades", 150)),
                )
        return f"[OK] Profil strategi '{spec.profile_id}' aktif ({'LIVE (FR-5.3 Graduated)' if live_certified else 'PAPER'}, reloaded={self._apply_reloaded_settings(load_settings(str(written)), ConfigManagementService)})."

    async def _execute_rollback_strategy_profile(self) -> str:
        """Roll back to previous_strategy_profile and reload runtime components."""
        if not getattr(self, "is_admin", False):
            return "[GAGAL] Akses Ditolak: Rollback profil strategi hanya diizinkan untuk Admin."
        from monika.application.services.config_management_service import ConfigManagementService
        from monika.core.config.settings import load_settings
        from monika.core.config.strategy_profiles import StrategyProfileService

        prev_pid, written = StrategyProfileService.rollback_previous_profile(publish_reload=True)
        return f"[OK] Profil strategi di-rollback ke '{prev_pid}' (reloaded={self._apply_reloaded_settings(load_settings(str(written)), ConfigManagementService)})."

    def _apply_reloaded_settings(self, updated_settings: dict[str, Any], cfg_svc: Any) -> bool:
        if isinstance(getattr(self, "settings", None), dict):
            self.settings.clear()
            self.settings.update(updated_settings)
        return bool(cfg_svc.reload_runtime_components(updated_settings))

    async def _execute_db_mutation(self, params: dict) -> str:
        """Eksekusi mutasi database terverifikasi (insert, update, delete) oleh Admin."""
        if not getattr(self, "is_admin", False):
            return "[GAGAL] Eksekusi ditolak: Hanya Admin yang dapat memodifikasi database."

        from monika.application.analysis.tools.handlers.db_tools import get_table_model_map
        from monika.application.analysis.tools.tool_guardrails import DATABASE_IMMUTABLE_TABLES

        table_name = str(params.get("table_name", "")).strip().lower()
        operation = str(params.get("operation", "")).strip().lower()
        target_id = params.get("target_id")
        data = params.get("data") or {}

        if table_name in DATABASE_IMMUTABLE_TABLES:
            return f"[GAGAL] Eksekusi dibatalkan: Tabel '{table_name}' bersifat audit-trail imutabel dan tidak boleh diubah/dihapus."

        table_map = get_table_model_map()
        if table_name not in table_map:
            return f"[GAGAL] Tabel '{table_name}' tidak ditemukan dalam skema database."

        model_cls = table_map[table_name]
        payload = data if isinstance(data, dict) else {}

        async with get_session() as session:
            outcome = await _get_chat_store().execute_admin_table_mutation(
                tx=session,
                table_name=table_name,
                operation=operation,
                target_id=target_id,
                data=payload,
                admin_user_id=str(self.user_id),
                model_cls=model_cls,
            )
            return outcome.message


ActionExecutionMixin = ActionExecutionComponent
__all__ = [
    "ActionExecutionComponent",
    "ActionExecutionMixin",
    "get_session",
    "_get_chat_runtime",
    "_get_chat_store",
    "logger",
]
