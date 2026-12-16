# ==============================================================================
# File: application/agent/chat/action_state.py
# ==============================================================================

"""
PendingAction lifecycle, session approvals, proposal confirmation, and denial circuit breaker.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, AsyncContextManager, Optional

from monika.application.agent.chat.base import _ChatAgentBase, _get_chat_store, logger
from monika.application.agent.chat.pending_actions import PendingAction


def get_session() -> AsyncContextManager[Any]:
    """Open a managed persistence transaction via AgentChatStorePort."""
    return _get_chat_store().open_tx()


class ActionStateComponent(_ChatAgentBase):
    """Mixin managing pending action state, session approval gates, and confirmations."""

    _HITL_CAPITAL_ACTION_TYPES = frozenset(
        {
            "place_order",
            "close_position",
            "close_paper_trade",
            "close_all_positions",
            "modify_sl_tp",
            "modify_paper_sl_tp",
            "partial_close_and_breakeven",
            "bulk_breakeven",
            "secure_positions",
            "set_trailing_stop",
            "cancel_order",
            "cancel_stale_pending_orders",
        }
    )

    def _resolve_hitl_ttls(self, action_type: str) -> tuple[int, int]:
        """Resolve (confirmation_ttl_seconds, max_unpresented_age_seconds) from HitlConfig settings."""
        hitl_cfg = (self.settings.get("hitl", {}) if isinstance(getattr(self, "settings", None), dict) else {}) or {}
        if action_type in self._HITL_CAPITAL_ACTION_TYPES:
            raw_ttl = hitl_cfg.get("pending_trade_ttl_seconds", 120)
        else:
            raw_ttl = hitl_cfg.get("pending_action_ttl_seconds", 300)
        raw_max_age = hitl_cfg.get("max_unpresented_age_seconds", 1800)
        ttl_sec = max(30, min(900, int(raw_ttl or (120 if action_type in self._HITL_CAPITAL_ACTION_TYPES else 300))))
        max_age = max(ttl_sec, min(7200, int(raw_max_age or 1800)))
        return ttl_sec, max_age

    async def mark_pending_presented(
        self,
        action_id: str,
        *,
        ttl_seconds: Optional[int] = None,
    ) -> Optional[PendingAction]:
        """Stamp UI presentation time so confirmation countdown begins when buttons appear, then persist."""
        action = await self.get_pending_action(action_id)
        if action is None:
            return None
        action.mark_presented(ttl_seconds=ttl_seconds)
        self._pending_actions[action_id] = action
        await self._persist_pending_action(action)
        return action

    def is_symbol_session_approved(self, symbol: str) -> bool:
        """Periksa apakah simbol memiliki izin approval aktif pada level sesi via UserApprovalService SSoT."""
        from monika.application.agent.harness.user_approval_service import get_user_approval_service

        scope_id = getattr(self, "_approval_scope_id", f"chat:{getattr(self, 'user_id', 'anon')}:{id(self)}")
        return get_user_approval_service().is_symbol_session_approved(scope_id, symbol)

    def add_session_approval(self, symbol: str) -> datetime:
        """Berikan izin sesi berdurasi 4 jam untuk simbol tertentu via UserApprovalService SSoT."""
        from monika.application.agent.harness.user_approval_service import get_user_approval_service

        scope_id = getattr(self, "_approval_scope_id", f"chat:{getattr(self, 'user_id', 'anon')}:{id(self)}")
        ttl = getattr(self, "SESSION_APPROVAL_TTL_HOURS", 4)
        expiry = get_user_approval_service().grant_symbol_session_approval(scope_id, symbol, ttl_hours=ttl)
        logger.info(
            f"[ChatAgent] Session approval granted for {symbol.strip().upper().replace('/', '')} "
            f"until {expiry.isoformat()} (TTL: {ttl}h)"
        )
        return expiry

    async def _persist_pending_action(self, action: PendingAction):
        """Save pending action to SystemConfig table in DB."""
        try:
            async with get_session() as session:
                await _get_chat_store().upsert_pending_action(
                    tx=session,
                    action_id=action.action_id,
                    payload_json=json.dumps(action.to_dict()),
                    description=f"Telegram pending action: {action.action_type}",
                )
                action.is_persisted = True
        except Exception as e:
            logger.debug(f"[ChatAgent] Could not persist pending action {action.action_id}: {e}")

    async def _delete_persisted_pending_action(self, action_id: str) -> None:
        """Remove persisted pending action from SystemConfig table."""
        try:
            async with get_session() as session:
                await _get_chat_store().delete_pending_action(tx=session, action_id=action_id)
        except Exception as e:
            logger.debug(f"[ChatAgent] Could not delete persisted pending action {action_id}: {e}")

    async def _claim_persisted_pending_action(self, action_id: str) -> bool:
        """
        Atomically delete persisted pending action from SystemConfig table.
        Returns True only if this caller was the one that deleted the row (atomic claim).
        """
        try:
            async with get_session() as session:
                deleted = await _get_chat_store().delete_pending_action(tx=session, action_id=action_id)
                return deleted > 0
        except Exception as e:
            logger.debug(f"[ChatAgent] Could not atomically claim pending action {action_id}: {e}")
            return False

    async def get_pending_action(self, action_id: str) -> Optional[PendingAction]:
        """Fetch pending action from memory or restore from DB."""
        action = self._pending_actions.get(action_id)
        if action:
            return action
        try:
            async with get_session() as session:
                store = _get_chat_store()
                payload = await store.get_pending_action_payload(tx=session, action_id=action_id)
                if payload:
                    data = json.loads(payload)
                    restored = PendingAction.from_dict(data)
                    if not restored.is_expired():
                        self._pending_actions[action_id] = restored
                        return restored
                    await store.delete_pending_action(tx=session, action_id=action_id)
        except Exception as e:
            logger.debug(f"[ChatAgent] Could not restore pending action {action_id}: {e}")
        return None

    def has_pending_action_in_memory(self, action_id: str) -> bool:
        """Return True if `action_id` is currently tracked in the in-memory pending map."""
        return action_id in getattr(self, "_pending_actions", {})

    async def expire_pending_action(self, action_id: str) -> Optional[PendingAction]:
        """Expire an unconfirmed pending action from memory and persistent store, returning it if cleared."""
        action = await self.get_pending_action(action_id)
        if not action or getattr(action, "is_confirmed", False):
            return None
        self._pending_actions.pop(action_id, None)
        await self._delete_persisted_pending_action(action_id)
        return action

    def _get_action_lock(self) -> asyncio.Lock:
        if not hasattr(self, "_action_lock") or self._action_lock is None:
            self._action_lock = asyncio.Lock()
        return self._action_lock

    async def approve_for_session(self, action_id: str) -> tuple[bool, str]:
        """Eksekusi aksi dan aktifkan approval sesi hanya jika eksekusi berhasil."""
        action = await self.get_pending_action(action_id)
        if not action:
            return False, "Action not found or already processed."
        symbol = str(action.params.get("symbol") or "")
        success, msg = await self.confirm_action(action_id)
        if success and symbol:
            self.add_session_approval(symbol)
            msg += (
                f"\n\n *Izin Sesi Aktif*: Sesi aktif untuk `{symbol.upper()}` "
                f"selama {self.SESSION_APPROVAL_TTL_HOURS} jam ke depan."
            )
        return success, msg

    def is_proposals_paused(self) -> bool:
        """Check if trading action proposals are currently paused by denial circuit breaker."""
        return self._proposals_paused

    def record_denial(self) -> tuple[bool, str]:
        """Record a denial; if consecutive denials reach threshold, trip circuit breaker."""
        self._consecutive_denials += 1
        if self._consecutive_denials >= self.DENIAL_BREAKER_THRESHOLD:
            self._proposals_paused = True
            return True, "Circuit breaker triggered: 3 consecutive denials. Auto-proposals paused."
        return False, f"Denial recorded ({self._consecutive_denials}/{self.DENIAL_BREAKER_THRESHOLD})."

    def resume_proposals(self) -> str:
        """Reset denial circuit breaker and re-enable action proposals."""
        self._consecutive_denials = 0
        self._proposals_paused = False
        return "Auto-proposals resumed. Agent may propose trading actions again."

    async def confirm_action(self, action_id: str) -> tuple[bool, str]:
        """
        Mengeksekusi usulan aksi setelah user konfirmasi.
        Dilindungi oleh lock konkurensi untuk mencegah eksekusi ganda (double-execution race).
        Returns: (success, message)
        """
        async with self._get_action_lock():
            action = await self.get_pending_action(action_id)
            if not action:
                return False, "Action not found or already processed."
            if action.is_expired():
                self._pending_actions.pop(action_id, None)
                await self._delete_persisted_pending_action(action_id)
                return False, f"Action expired ({action.ttl_seconds}-second timeout). Please request again."

            # Pop immediately within the lock to claim exclusive ownership
            if getattr(action, "is_persisted", False):
                claimed_db = await self._claim_persisted_pending_action(action_id)
                self._pending_actions.pop(action_id, None)
                if not claimed_db:
                    return False, "Action not found or already processed by another request."
            else:
                had_mem = self._pending_actions.pop(action_id, None) is not None
                if not had_mem:
                    return False, "Action not found or already processed by another request."
            self._consecutive_denials = 0  # Reset on approval

        # Execute claimed action outside the lock to avoid blocking other actions
        try:
            result_msg = await self._execute_action(action)
            is_success = not result_msg.startswith("[GAGAL]") and not result_msg.startswith("[ERROR]")
            async with get_session() as session:
                await _get_chat_store().log_activity(
                    tx=session,
                    category="trading",
                    description=f"Telegram user {self.user_id} CONFIRMED: {action.description} → {result_msg}",
                    actor="telegram_chat_agent",
                )
            return is_success, result_msg
        except Exception as e:
            logger.error(f"Action execution failed: {e}")
            return False, f"Execution failed: {e}"

    async def reject_action(self, action_id: str) -> str:
        """Menghapus usulan aksi setelah user menolak."""
        action = await self.get_pending_action(action_id)
        if not action:
            return "Action not found."

        self._pending_actions.pop(action_id, None)
        await self._delete_persisted_pending_action(action_id)

        self._consecutive_denials += 1
        if self._consecutive_denials >= self.DENIAL_BREAKER_THRESHOLD:
            self._proposals_paused = True
            notice = (
                f"Action rejected: {action.description}\n\n"
                "[PERINGATAN] Circuit breaker tripped: 3 consecutive denials. "
                "Auto-proposals paused. Use /resume_proposals to re-enable."
            )
        else:
            notice = f"Action rejected: {action.description}"

        async with get_session() as session:
            await _get_chat_store().log_activity(
                tx=session,
                category="trading",
                description=f"Telegram user {self.user_id} REJECTED: {action.description} (consecutive_denials={self._consecutive_denials})",
                actor="telegram_chat_agent",
            )
        return notice

    def _create_pending_action(self, proposed: dict) -> Optional[PendingAction]:
        """Ubah call PROPOSE_ACTION dari AI menjadi objek PendingAction."""
        if self._proposals_paused:
            logger.warning("[ChatAgent] Action proposal suppressed: denial circuit breaker is tripped.")
            return None

        action_type = proposed.get("action_type")
        params = proposed.get("params", {})
        description = proposed.get("description", str(proposed))

        if action_type not in (
            "place_order",
            "close_position",
            "close_paper_trade",
            "pause_trading",
            "resume_trading",
            "modify_sl_tp",
            "modify_paper_sl_tp",
            "cancel_trigger",
            "save_market_intelligence",
            "db_mutation",
            "close_all_positions",
            "bulk_breakeven",
            "secure_positions",
            "cancel_order",
            "cancel_stale_pending_orders",
            "set_trailing_stop",
            "update_config",
            "update_user_preference",
            "execute_terminal_command",
            "desktop_gui_action",
            "mcp_write",
            "file_write",
            "exit_plan_mode",
            "partial_close_and_breakeven",
            "hitl_tool_execution",
            "activate_strategy_profile",
            "rollback_strategy_profile",
        ):
            logger.warning(f"Unknown proposed action type: {action_type}")
            return None

        _ADMIN_ONLY_ACTIONS = (
            "mcp_write",
            "file_write",
            "exit_plan_mode",
            "desktop_gui_action",
            "execute_terminal_command",
            "db_mutation",
            "update_config",
            "hitl_tool_execution",
            "activate_strategy_profile",
            "rollback_strategy_profile",
        )
        if action_type in _ADMIN_ONLY_ACTIONS and not getattr(self, "is_admin", False):
            logger.warning(f"[ChatAgent] {action_type} proposal rejected: admin access is required.")
            return None

        if action_type == "db_mutation":
            tbl = params.get("table_name", "unknown")
            op = str(params.get("operation", "unknown")).upper()
            tid = params.get("target_id", "N/A")
            rsn = proposed.get("reason") or params.get("reason", "")
            description = (
                f"Modifikasi Database:\n"
                f"• Tabel: {tbl}\n"
                f"• Operasi: {op} (ID: {tid})\n"
                f"• Data: {json.dumps(params.get('data', {}))}\n"
                f"• Alasan: {rsn}"
            )
        elif action_type == "close_all_positions":
            flt = params.get("filter", "all")
            rsn = proposed.get("reason") or params.get("reason", "Permintaan penutupan posisi massal")
            description = f"Tutup Posisi Massal:\n• Filter: {flt}\n• Alasan: {rsn}"
        elif action_type in ("bulk_breakeven", "secure_positions"):
            sym = params.get("symbol", "SEMUA")
            op = params.get("only_profit", True)
            description = f"Amankan Posisi ke Breakeven:\n• Simbol: {sym}\n• Hanya Profit: {op}"
        elif action_type == "cancel_stale_pending_orders":
            max_age = params.get("max_age_hours", 24)
            description = f"Batalkan Stale Pending Order:\n• Usia Maksimal: {max_age} jam"
        elif action_type == "set_trailing_stop":
            target = params.get("symbol") or params.get("ticket") or "Semua posisi"
            tp = params.get("trailing_pips") or params.get("pips", "N/A")
            description = f"Set Trailing Stop:\n• Target: {target}\n• Trailing Pips: {tp}"
        elif action_type == "update_config":
            k = params.get("key") or params.get("parameter")
            v = params.get("value")
            description = f"Update Konfigurasi Sistem:\n• Parameter: {k}\n• Nilai Baru: {v}"
        elif action_type == "update_user_preference":
            c = params.get("category", "general")
            k = params.get("key", "preference")
            v = params.get("value")
            description = f"Update Preferensi User:\n• Kategori: {c}\n• Kunci: {k}\n• Nilai: {v}"
        elif action_type == "execute_terminal_command":
            cmd = params.get("command") or params.get("cmd") or "N/A"
            description = f"Eksekusi Shell Command:\n• Command: `{cmd}`"
        elif action_type == "desktop_gui_action":
            act = params.get("action", "unknown")
            description = f"Desktop GUI Interaction:\n• Aksi: {act}\n• Detail: {json.dumps(params)}"
        elif action_type == "mcp_write":
            tool_name = params.get("tool_name", "unknown")
            tool_args = params.get("args", {})
            description = f"MCP Write Tool:\n• Tool: {tool_name}\n• Args: {json.dumps(tool_args)}"
        elif action_type == "file_write":
            tool_name = params.get("tool_name", "unknown")
            tool_args = params.get("args", {})
            file_path = tool_args.get("path", "unknown") if isinstance(tool_args, dict) else "unknown"
            description = f"File Write Tool:\n• Tool: {tool_name}\n• Path: {file_path}"
        elif action_type == "partial_close_and_breakeven":
            tck = params.get("ticket")
            vol = params.get("volume") or params.get("lots")
            description = f"Partial Close & Geser Breakeven:\n• Tiket: #{tck}\n• Volume Ditutup: {vol} lot\n• SL Sisa: Geser ke BE (harga entri)"
        elif action_type == "hitl_tool_execution":
            t_name = str(params.get("tool_name", "unknown"))
            t_args = params.get("args", {})
            if t_name in {"register_ai_model", "remove_ai_model", "manage_ai_provider", "switch_agent_model"}:
                description = format_model_catalog_hitl_description(t_name, t_args)
            else:
                description = f"Aksi Terproteksi (HITL):\n• Tool: {t_name}\n• Detail: {proposed.get('description') or json.dumps(t_args, default=str)[:200]}"
        elif action_type == "activate_strategy_profile":
            pid = params.get("profile_id", "unknown")
            mode_raw = str(params.get("target_mode") or params.get("mode") or "PAPER").upper()
            mode_lbl = "LIVE — FR-5.3 Graduated" if mode_raw == "LIVE" else "PAPER"
            pos_cnt = params.get("open_positions_count", 0)
            fpnl = params.get("floating_pnl")
            pos_line = f"• Posisi Aktif: {pos_cnt}" + (
                f" (Floating PnL: ${float(fpnl):+,.2f})" if fpnl is not None else ""
            )
            sc = params.get("scorecard") or params.get("metrics") or {}
            sc_lines = [
                f"  - OOS Profit Factor: {sc.get('oos_pf', 'N/A')} | Trades/Minggu: {sc.get('trades_per_week', 'N/A')}",
                f"  - Minggu Profit: {sc.get('profitable_weeks_pct', 'N/A')}% | Max DD: {sc.get('max_drawdown_pct', 'N/A')}%",
                f"  - DSR: {sc.get('dsr', 'N/A')} | FDR q: {sc.get('fdr_q', 'N/A')} | PBO: {sc.get('cscv_pbo', 'N/A')}",
            ]
            description = (
                f"Aktivasi Profil Strategi:\n"
                f"• Profil: {pid}\n"
                f"• Mode: {mode_lbl}\n"
                f"{pos_line}\n"
                f"• 8-Point Statistical Scorecard:\n" + "\n".join(sc_lines)
            )
        elif action_type == "rollback_strategy_profile":
            pid = params.get("previous_profile_id") or params.get("profile_id") or "previous"
            rsn = proposed.get("reason") or params.get("reason") or "Rollback ke profil sebelumnya"
            description = f"Rollback Profil Strategi:\n• Target Profil: {pid}\n• Alasan: {rsn}"

        # HIGH-2: Tool Guardrail validation
        verdict = self.guardrail_controller.validate_tool_call(
            tool_name="propose_action",
            args={"action_type": action_type, "params": params},
            context={"trading_paused": self._proposals_paused, "is_admin": getattr(self, "is_admin", False)},
        )
        if not verdict.allowed:
            logger.warning(f"[ChatAgent] Action proposal blocked by guardrail ({verdict.guard_name}): {verdict.reason}")
            return None

        action_id = str(uuid.uuid4())[:8]
        ttl_sec, max_age_sec = self._resolve_hitl_ttls(str(action_type))
        return PendingAction(
            action_id=action_id,
            action_type=action_type,
            params=params,
            description=description,
            ttl_seconds=ttl_sec,
            max_pending_age_seconds=max_age_sec,
        )


def format_model_catalog_hitl_description(tool_name: str, tool_args: Any) -> str:
    """Build a bounded (<3500 char) Security & Economics Diff block for HITL approval UI/Telegram."""
    from monika.core.security.log_redactor import redact_sensitive_text

    args = tool_args if isinstance(tool_args, dict) else {}
    lines: list[str] = [f"Aksi Katalog Model/Provider ({tool_name}):"]
    if tool_name == "register_ai_model":
        model_id = str(args.get("model_id") or args.get("id") or "?")
        provider = str(args.get("provider") or "?")
        wire = str(args.get("wire_model") or model_id)
        pricing_raw = args.get("pricing")
        pricing: dict[str, Any] = pricing_raw if isinstance(pricing_raw, dict) else {}
        caps_raw = args.get("capabilities")
        caps: dict[str, Any] = caps_raw if isinstance(caps_raw, dict) else {}
        cost_tier = str(args.get("cost_tier") or ("free" if pricing.get("is_free") else "balanced"))
        in_p = pricing.get("input_per_1m", 0.0)
        out_p = pricing.get("output_per_1m", 0.0)
        econ_badge = (
            "Wajib Verifikasi Discovery Tier-1"
            if (cost_tier == "free" or pricing.get("is_free"))
            else f"tier={cost_tier}"
        )
        lines.extend(
            [
                f"• Model / Provider: {model_id} @ {provider} (wire: {wire})",
                f"• Ekonomi & Billing: {econ_badge} | in=${in_p}/1M, out=${out_p}/1M",
                f"• Kapabilitas: ctx={caps.get('context_window', 32768)}, max_out={caps.get('max_output_tokens', 4096)}, tools={caps.get('supports_tool_calling', True)}, vision={caps.get('supports_vision', False)}",
                f"• Endpoint Security: allow_local_endpoint=False | base_url={args.get('base_url') or 'provider default'}",
            ]
        )
        if args.get("assign_roles"):
            lines.append(f"• Role Target: {args.get('assign_roles')} (slot={args.get('slot') or 'primary'})")
    elif tool_name == "remove_ai_model":
        lines.extend(
            [
                f"• Hapus Model: {args.get('model_id') or '?'}",
                f"• Pengganti Role (Atomik): {args.get('replace_with') or 'None (fail-closed jika masih dipakai role)'}",
            ]
        )
    elif tool_name == "manage_ai_provider":
        lines.extend(
            [
                f"• Operasi Provider: {args.get('action') or 'upsert'} -> {args.get('provider_id') or '?'} ({args.get('kind') or 'direct'}/{args.get('protocol') or 'openai_chat'})",
                f"• Endpoint & Security: allow_local_endpoint=False (SSRF guarded) | url={args.get('base_url') or 'default/CLI'}",
                f"• Auth / Env: mode={args.get('auth_mode') or 'api_key'} | env={args.get('api_key_env') or 'none'} | cascade={bool(args.get('force_cascade', False))}",
            ]
        )
    else:
        lines.extend(
            [
                f"• Switch Model: {args.get('model_id') or '?'} -> role={args.get('target_roles') or args.get('target') or 'chat_medium, chat_deep'}",
                f"• Slot / Thinking: slot={args.get('slot') or 'primary'} | thinking={args.get('thinking') or 'auto'}",
            ]
        )
    if args.get("grounding_urls"):
        lines.append(f"• Grounding Refs: {', '.join(str(u) for u in list(args.get('grounding_urls') or [])[:3])}")
    if args.get("reason"):
        lines.append(f"• Alasan: {args.get('reason')}")
    return redact_sensitive_text("\n".join(lines))[:3500]


ActionStateMixin = ActionStateComponent
