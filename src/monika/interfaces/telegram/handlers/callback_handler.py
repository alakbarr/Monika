# ==============================================================================
# File: interfaces/telegram/handlers/callback_handler.py
# ==============================================================================

"""
Inline keyboard callback query handler mixin for Telegram bot.
Dispatches action callbacks for approvals, trading commands, plugin toggles, and UI interactions.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import time
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Dict, List, Optional, Set, Tuple

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Message, Update
from telegram.constants import ParseMode
from telegram.ext import ContextTypes

from monika.interfaces.telegram.base import _TelegramBotMixinBase

logger = logging.getLogger(__name__)


class TelegramCallbackHandlerMixin(_TelegramBotMixinBase):
    """Mixin providing inline keyboard callback query dispatch for TelegramBot."""

    async def _handle_callback(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        query = update.callback_query
        if not query:
            return
        await query.answer()  # Acknowledge to remove loading spinner

        if not self._is_authorized(update):
            await query.edit_message_text("[AKSES DITOLAK] Unauthorized.")
            return

        user_id = update.effective_user.id if update.effective_user else 0
        data = query.data or ""

        if data == "cancel":
            await query.edit_message_text("[GAGAL] Dibatalkan.")
            return

        if data.startswith("cmd:"):
            cmd_target = data.split(":", 1)[1]
            handler_method = getattr(self, f"_cmd_{cmd_target}", None)
            if handler_method:
                if update.message is None and isinstance(query.message, Message):
                    update.message = query.message
                await handler_method(update, ctx)
            else:
                await query.edit_message_text(f"Command `/{cmd_target}` is not available via shortcut.")
            return

        if data.startswith("closeall:confirm:"):
            if not self._is_admin(update):
                await query.answer("[AKSES DITOLAK] Likuidasi portofolio hanya diizinkan untuk Admin.", show_alert=True)
                return
            nonce = data.split(":", 2)[2]
            stored = getattr(self, "_active_nonces", {}).pop(nonce, None)

            if not stored or time.time() > stored.get("expires", 0):
                await query.edit_message_text("[PERINGATAN] Confirmation expired or invalid.")
                return
            await query.edit_message_text("[DARURAT] Memproses likuidasi seluruh posisi terbuka...")
            if self.execution_service:
                if hasattr(self.execution_service, "close_all_positions"):
                    result = await self.execution_service.close_all_positions(comment="TG:CloseAll")
                elif hasattr(self.execution_service, "kill_switch"):
                    result = await self.execution_service.kill_switch("Telegram /closeall command")
                else:
                    result = {"status": "error", "message": "Method close_all_positions not available"}
                closed = result.get("closed", 0)
                total = result.get("total", 0)
                await query.edit_message_text(f"[BERHASIL] Close All Selesai: {closed}/{total} posisi ditutup.")
            else:
                await query.edit_message_text("[PERINGATAN] ExecutionService tidak terhubung.")
            return

        if data.startswith("unsuspend_all:confirm:"):
            if not self._is_admin(update):
                await query.answer("[AKSES DITOLAK] Unsuspend hanya diizinkan untuk Admin.", show_alert=True)
                return
            nonce = data.split(":", 2)[2]
            stored = getattr(self, "_active_nonces", {}).pop(nonce, None)

            if not stored or time.time() > stored.get("expires", 0):
                await query.edit_message_text("[PERINGATAN] Confirmation expired or invalid.")
                return
            from monika.application.analytics.paper_tracker import PaperTracker
            from monika.infrastructure.database.db import get_session

            tracker = PaperTracker(self.settings)
            async with get_session() as session:
                cleared = await tracker.unsuspend_all(session)
                if cleared:
                    await query.edit_message_text(f"[ OK ] Berhasil membuka blokir semua simbol: {', '.join(cleared)}")
                else:
                    await query.edit_message_text("[ INFO ] Tidak ada simbol yang sedang tersuspensi.")
            return

        if data.startswith("profile:confirm:"):
            if not self._is_admin(update):
                await query.answer("[AKSES DITOLAK] Profil strategi hanya diizinkan untuk Admin.", show_alert=True)
                return
            nonce = data.split(":", 2)[2]
            stored = getattr(self, "_active_nonces", {}).pop(nonce, None)
            if not stored or time.time() > stored.get("expires", 0):
                await query.edit_message_text("[PERINGATAN] Confirmation expired or invalid.")
                return
            profile_id = str(stored.get("profile_id") or "")
            raw_dm = stored.get("decision_mode")

            from monika.core.config.settings import load_settings
            from monika.core.config.strategy_profiles import DecisionMode, StrategyProfileService
            from monika.infrastructure.database.db import get_session
            from monika.infrastructure.database.models import ActivityLog
            from monika.interfaces.dashboard.routes.config import reload_runtime_components

            dm_override: DecisionMode | None = None
            if raw_dm == "quant_profile":
                dm_override = "quant_profile"
            elif raw_dm == "hybrid":
                dm_override = "hybrid"
            elif raw_dm == "ai_only":
                dm_override = "ai_only"

            written = StrategyProfileService.apply_profile(
                profile_id,
                decision_mode_override=dm_override,
                preserve_paper_trading=True,
                publish_reload=True,
            )
            updated_settings = load_settings(str(written))
            if hasattr(self, "settings") and isinstance(self.settings, dict):
                self.settings.clear()
                self.settings.update(updated_settings)
            reloaded = reload_runtime_components(updated_settings)

            async with get_session() as session:
                session.add(
                    ActivityLog(
                        category="system",
                        description=f"Strategy profile '{profile_id}' confirmed via Telegram (reloaded={reloaded})",
                        actor="telegram_admin",
                    )
                )
                await session.commit()

            eff_dm = dm_override or updated_settings.get("trading", {}).get("decision_mode", "quant_profile")
            await query.edit_message_text(
                f"[BERHASIL] Profil strategi `{profile_id}` diterapkan (mode=`{eff_dm}`, paper/live preserved, reloaded={reloaded})."
            )
            return

        if data.startswith("override:confirm:"):
            if not self._is_admin(update):
                await query.answer("[AKSES DITOLAK] Override risiko hanya diizinkan untuk Admin.", show_alert=True)
                return
            nonce = data.split(":", 2)[2]
            stored = getattr(self, "_active_nonces", {}).pop(nonce, None)
            if not stored or time.time() > stored.get("expires", 0):
                await query.edit_message_text("[PERINGATAN] Confirmation expired or invalid.")
                return
            if stored.get("user_id") is not None and stored.get("user_id") != user_id:
                await query.edit_message_text("[AKSES DITOLAK] Confirmation token belongs to a different operator.")
                return
            updated_fields = stored.get("updated_fields", {})
            param = stored.get("param", "")

            from monika.application.services.risk_control_service import RiskControlService
            from monika.infrastructure.database.db import get_session
            from monika.interfaces.dashboard.routes.config import reload_runtime_components

            try:
                async with get_session() as session:
                    await RiskControlService.apply_risk_override(
                        session=session,
                        payload_dict=updated_fields,
                        actor="telegram_admin",
                        reason=f"Risk override confirmed via Telegram: {updated_fields if param != 'reset' else 'RESET'}",
                        settings=self.settings if isinstance(getattr(self, "settings", None), dict) else None,
                        reset=(param == "reset"),
                        reload_fn=reload_runtime_components,
                    )
            except Exception as val_err:
                await query.edit_message_text(f"[GAGAL] Override ditolak: {val_err}")
                return

            await query.edit_message_text(
                f"[BERHASIL] Risk parameter override applied & hot-reloaded: {updated_fields if param != 'reset' else 'RESET ALL'}"
            )
            return

        if data.startswith("plg:"):
            from monika.application.plugins.engine.installer import (
                get_community_catalog,
                list_all_plugins_status,
                run_pip_install,
                toggle_plugin_state,
            )

            if data == "plg:ref":
                plugins = list_all_plugins_status()
                text = self._build_plugins_text(plugins)
                markup = self._build_plugins_keyboard(plugins)
                try:
                    await query.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=markup)
                except Exception:
                    pass
                return

            if data == "plg:cat":
                catalog = get_community_catalog()
                lines = ["[MODUL] <b>KATALOG MARKETPLACE PLUG-IN MONIKA</b>\n"]
                kb = []
                for idx, item in enumerate(catalog):
                    lines.append(
                        f"• <b>{item['name']}</b> (<code>{item['package']}</code>)\n  <i>{item['description']}</i>\n"
                    )
                    kb.append(
                        [InlineKeyboardButton(f"[TERIMA] Install {item['name'][:20]}", callback_data=f"plg:inst:{idx}")]
                    )
                kb.append([InlineKeyboardButton("[PLUGIN] Plugins Terpasang", callback_data="plg:ref")])
                try:
                    await query.edit_message_text(
                        "\n".join(lines), parse_mode=ParseMode.HTML, reply_markup=InlineKeyboardMarkup(kb)
                    )
                except Exception:
                    pass
                return

            if data.startswith("plg:t:"):
                if not self._is_admin(update):
                    await query.answer(
                        "[AKSES DITOLAK] Hanya Admin yang berhak mengubah status plugin.", show_alert=True
                    )
                    return
                plugin_id = data.split(":", 2)[2]
                plugins = {p["id"]: p for p in list_all_plugins_status()}
                if plugin_id in plugins:
                    p = plugins[plugin_id]
                    if not p.get("can_toggle", True):
                        await query.answer(
                            "[PERINGATAN] Komponen inti (core) tidak dapat dinonaktifkan.", show_alert=True
                        )
                        return
                    new_state = not p["enabled"]
                    ok, msg = toggle_plugin_state(plugin_id, p["category"], new_state)
                    await query.answer(
                        f"{'[AKTIF] Diaktifkan' if new_state else '[NONAKTIF] Dinonaktifkan'}: {plugin_id}"
                    )
                    new_plugins = list_all_plugins_status()
                    new_text = self._build_plugins_text(new_plugins)
                    new_markup = self._build_plugins_keyboard(new_plugins)
                    try:
                        await query.edit_message_text(new_text, parse_mode=ParseMode.HTML, reply_markup=new_markup)
                    except Exception:
                        pass
                else:
                    await query.answer(f"Plugin {plugin_id} tidak ditemukan.")
                return

            if data.startswith("plg:inst:"):
                if not self._is_admin(update):
                    await query.answer("[AKSES DITOLAK] Hanya Admin yang berhak menginstall plugin.", show_alert=True)
                    return
                pkg_arg = data.split(":", 2)[2]
                catalog = get_community_catalog()
                if pkg_arg.isdigit() and int(pkg_arg) < len(catalog):
                    pkg = catalog[int(pkg_arg)]["package"]
                else:
                    pkg = pkg_arg
                await query.answer(f"Memulai instalasi {pkg}...", show_alert=False)
                await query.edit_message_text(
                    f"[MEMPROSES] <b>Sedang menginstall via pip:</b> <code>{pkg}</code>...\n<i>Mohon tunggu sebentar...</i>",
                    parse_mode=ParseMode.HTML,
                )

                import html as html_lib

                success, out = await asyncio.to_thread(run_pip_install, pkg)
                safe_pkg = html_lib.escape(str(pkg))
                safe_out = html_lib.escape(str(out)[-300:])
                if success:
                    res_text = f"[BERHASIL] <b>Instalasi Berhasil:</b> <code>{safe_pkg}</code>\n\n<pre>{safe_out}</pre>"
                else:
                    res_text = f"[GAGAL] <b>Instalasi Gagal:</b> <code>{safe_pkg}</code>\n\n<pre>{safe_out}</pre>"

                kb = [[InlineKeyboardButton("[PLUGIN] Kembali ke Plugins", callback_data="plg:ref")]]
                await query.edit_message_text(
                    res_text, parse_mode=ParseMode.HTML, reply_markup=InlineKeyboardMarkup(kb)
                )
                return

        if data.startswith("fallback:"):
            if not self._is_admin(update):
                await query.answer("[AKSES DITOLAK] Fallback approval only permitted for Admin.", show_alert=True)
                return
            parts = data.split(":")
            if len(parts) >= 3:
                action = parts[1]
                fallback_id = parts[2]
            else:
                action = parts[1]
                fallback_id = None

            if not hasattr(self, "_fallback_events") or fallback_id not in self._fallback_events:
                await query.edit_message_text("[PERINGATAN] Request fallback ini sudah kedaluwarsa atau dijawab.")
                return

            tg_event = self._fallback_events[fallback_id]
            tg_result = self._fallback_results[fallback_id]

            if tg_event.is_set():
                await query.edit_message_text(
                    "[PERINGATAN] Request fallback ini sudah kedaluwarsa atau dijawab dari terminal."
                )
                return

            if action == "once":
                tg_result["approved"] = True
                tg_result["always"] = False
                await query.edit_message_text("[BERHASIL] Fallback disetujui (1 Siklus).")
            elif action == "always":
                tg_result["approved"] = True
                tg_result["always"] = True
                await query.edit_message_text("[BERHASIL] Fallback disetujui (Seterusnya).")
            elif action == "reject":
                tg_result["approved"] = False
                tg_result["always"] = False
                await query.edit_message_text("[GAGAL] Fallback ditolak.")

            tg_event.set()

            # Cleanup
            self._fallback_events.pop(fallback_id, None)
            self._fallback_results.pop(fallback_id, None)

        if data.startswith("pause:confirm"):
            if not self._is_admin(update):
                await query.answer("[AKSES DITOLAK] Pause command only permitted for Admin.", show_alert=True)
                return

            parts = data.split(":")
            nonce = parts[2] if len(parts) >= 3 else ""
            reason = "Paused via Telegram"
            duration_hours = None
            duration_desc = ""
            if not nonce or not hasattr(self, "_active_nonces"):
                await query.edit_message_text("[PERINGATAN] Konfirmasi jeda trading tidak valid atau token absen.")
                return
            if True:
                entry = self._active_nonces.get(nonce)
                exp = (
                    entry
                    if isinstance(entry, (int, float))
                    else (entry.get("expires", 0) if isinstance(entry, dict) else 0)
                )
                if exp < time.time():
                    await query.edit_message_text("[PERINGATAN] Konfirmasi jeda trading ini sudah kedaluwarsa.")
                    return
                if isinstance(entry, dict):
                    if entry.get("user_id") is not None and entry.get("user_id") != user_id:
                        await query.edit_message_text(
                            "[AKSES DITOLAK] Confirmation token belongs to a different operator."
                        )
                        return
                    reason = entry.get("reason", reason)
                    duration_hours = entry.get("duration_hours")
                    duration_desc = entry.get("duration_desc", "")
                self._active_nonces.pop(nonce, None)

            from monika.application.bootstrap import resolve_shared_risk_gate
            from monika.infrastructure.database.db import get_session

            gate = getattr(getattr(self, "execution_service", None), "risk_gate", None) or resolve_shared_risk_gate(
                self.settings
            )
            async with get_session() as session:
                await gate.pause_trading(session, reason, duration_hours=duration_hours)
            dur_msg = f"\nDurasi: {duration_desc} (auto-unpause aktif)" if duration_desc else ""
            await query.edit_message_text(
                f"[DIJEDA] *Trading berhasil dijeda.*\nAlasan: {reason}{dur_msg}", parse_mode=ParseMode.MARKDOWN
            )
            return

        if data.startswith("killswitch:confirm"):
            if not self._is_admin(update):
                await query.answer("[AKSES DITOLAK] Kill Switch only permitted for Admin.", show_alert=True)
                return

            parts = data.split(":")
            nonce = parts[2] if len(parts) >= 3 else ""
            if not nonce or not hasattr(self, "_active_nonces"):
                await query.edit_message_text("[PERINGATAN] Konfirmasi kill switch tidak valid atau token absen.")
                return
            if True:
                entry = self._active_nonces.get(nonce)
                if not entry:
                    await query.edit_message_text(
                        "[PERINGATAN] Konfirmasi kill switch ini sudah kedaluwarsa atau telah digunakan."
                    )
                    return
                exp = (
                    entry
                    if isinstance(entry, (int, float))
                    else (entry.get("expires", 0.0) if isinstance(entry, dict) else 0.0)
                )
                if exp < time.time():
                    await query.edit_message_text(
                        "[PERINGATAN] Konfirmasi kill switch ini sudah kedaluwarsa atau telah digunakan."
                    )
                    self._active_nonces.pop(nonce, None)
                    return
                if isinstance(entry, dict) and entry.get("user_id") is not None and entry.get("user_id") != user_id:
                    await query.edit_message_text("[AKSES DITOLAK] Confirmation token belongs to a different operator.")
                    return
                # Single-use: hapus nonce segera setelah divalidasi
                self._active_nonces.pop(nonce, None)

            await query.edit_message_text("[MEMPROSES] Menjalankan kill switch...")
            from monika.application.services.trading_service import TradingService
            from monika.infrastructure.database.db import get_session

            try:
                async with get_session() as session:
                    await TradingService.emergency_kill(session, reason="Telegram kill switch", actor="telegram_admin")
            except Exception as e:
                logger.warning(f"[TelegramBot] TradingService kill switch record: {e}")

            if self.execution_service:
                result = await self.execution_service.kill_switch("Telegram kill switch")
                await query.edit_message_text(
                    f"[BERHENTI] *Kill switch selesai.*\nDitutup: {result['closed']}/{result['total']} posisi",
                    parse_mode=ParseMode.MARKDOWN,
                )
            else:
                await query.edit_message_text(
                    "[BERHENTI] Kill switch diaktifkan di database. ExecutionService tidak terhubung."
                )
            return

        if data.startswith("close:"):
            if not self._is_admin(update):
                await query.answer("[AKSES DITOLAK] Close position command only permitted for Admin.", show_alert=True)
                return
            parts = data.split(":")
            try:
                ticket = int(parts[1])
                if ticket <= 0:
                    raise ValueError("ticket must be > 0")
                volume = float(parts[2]) if len(parts) > 2 and parts[2] != "None" else None
                if volume is not None and (not math.isfinite(volume) or volume <= 0.0):
                    raise ValueError("volume must be finite > 0")
            except ValueError, IndexError:
                await query.edit_message_text("[GAGAL] Parameter penutupan posisi tidak valid (Fail-Closed).")
                return
            if self.execution_service:
                result = await self.execution_service.close_position_by_ticket(
                    ticket, requested_by="telegram_admin", reason="Manual close", volume=volume, lots=volume
                )
                if result.get("success"):
                    vol_txt = f" ({volume} lot)" if volume else ""
                    await query.edit_message_text(
                        f"[BERHASIL] Posisi #{ticket}{vol_txt} ditutup.\nProfit: {result.get('profit', 'N/A')}",
                    )
                else:
                    await query.edit_message_text(f"[GAGAL] Gagal tutup: {result.get('error')}")
            else:
                await query.edit_message_text("[PERINGATAN] ExecutionService tidak terhubung.")
            return

        if data.startswith("be:"):
            if not self._is_admin(update):
                await query.answer(
                    "[AKSES DITOLAK] Hanya Admin yang dapat memindahkan SL ke breakeven.", show_alert=True
                )
                return
            ticket = int(data.split(":", 1)[1])
            await query.edit_message_text(f"[MEMPROSES] Menggeser Stop Loss #{ticket} ke breakeven...")
            from monika.application.execution.execution_service import ExecutionService

            sync = ExecutionService(self.settings)
            res = await sync.apply_immediate_breakeven(ticket=ticket)
            if res.get("status") == "success":
                await query.edit_message_text(f"[BERHASIL] SL #{ticket} dipindahkan ke breakeven.")
            else:
                await query.edit_message_text(f"[GAGAL] Gagal breakeven #{ticket}: {res.get('message', 'Unknown')}")
            return

        if data == "bulk_be":
            if not self._is_admin(update):
                await query.answer(
                    "[AKSES DITOLAK] Hanya Admin yang dapat memindahkan SL ke breakeven.", show_alert=True
                )
                return
            await query.edit_message_text("[MEMPROSES] Menggeser seluruh posisi profit ke breakeven...")
            from monika.application.execution.execution_service import ExecutionService

            sync = ExecutionService(self.settings)
            res = await sync.apply_immediate_breakeven(only_profit=True)
            cnt = res.get("breakeven_count", 0)
            await query.edit_message_text(f"[BERHASIL] Bulk Breakeven diterapkan pada {cnt} posisi.")
            return

        if data.startswith("appr_yes:"):
            if not self._is_admin(update):
                await query.answer("[AKSES DITOLAK] Approval hanya diizinkan untuk Admin.", show_alert=True)
                return
            token = data.split(":", 1)[1]
            from monika.domain.risk.approval_hub import ApprovalHub

            hub = ApprovalHub.get_instance()
            success, msg = await hub.approve(token, operator=f"tg_{user_id}")
            icon = "✅ [DISETUJUI]" if success else "⚠️ [GAGAL]"
            await query.edit_message_text(f"{icon} {msg}")
            return

        if data.startswith("appr_no:"):
            if not self._is_admin(update):
                await query.answer("[AKSES DITOLAK] Penolakan hanya diizinkan untuk Admin.", show_alert=True)
                return
            token = data.split(":", 1)[1]
            from monika.domain.risk.approval_hub import ApprovalHub

            hub = ApprovalHub.get_instance()
            success, msg = await hub.reject(token, operator=f"tg_{user_id}", reason="Ditolak via tombol Telegram")
            await query.edit_message_text(f"❌ [DITOLAK] Permintaan approval #{token[:8]} dibatalkan.")
            return

        if data == "mdl:menu":
            if not self._is_admin(update):
                await query.answer("[AKSES DITOLAK] Penggantian model hanya diizinkan untuk Admin.", show_alert=True)
                return
            from monika.infrastructure.providers.runtime_model_registry import RuntimeModelRegistry

            role_labels = [
                ("chat_telegram", "Chat Bot Assistant"),
                ("general", "General Assistant"),
                ("devops", "DevOps / Coding"),
                ("debate_judge", "Debate Judge"),
                ("debate_bull", "Bull Specialist"),
                ("debate_bear", "Bear Specialist"),
                ("macro_analyst", "Macro Analyst"),
            ]
            task_roles_cfg = (self.settings or {}).get("llm", {}).get("task_roles", {})
            overrides = RuntimeModelRegistry.get_instance().get_all_overrides()
            roles: list[tuple[str, str]] = []
            seen_roles: set[str] = set()
            for r, label in role_labels:
                if (
                    not task_roles_cfg or r in task_roles_cfg or r in ("chat_telegram", "debate_judge", "macro_analyst")
                ) and len(f"mdl:r:{r}".encode("utf-8")) <= 64:
                    roles.append((r, label))
                    seen_roles.add(r)
            for extra_r in list(overrides.keys()) + list(task_roles_cfg.keys()):
                if len(roles) >= 10:
                    break
                if extra_r not in seen_roles and len(f"mdl:r:{extra_r}".encode("utf-8")) <= 64:
                    roles.append((extra_r, extra_r.replace("_", " ").title()))
                    seen_roles.add(extra_r)
            kb = [[InlineKeyboardButton(label, callback_data=f"mdl:r:{r}")] for r, label in roles]
            kb.append([InlineKeyboardButton("« Kembali", callback_data="cmd:model")])
            await query.edit_message_text(
                "Pilih <b>Role</b> yang ingin diubah modelnya:",
                parse_mode=ParseMode.HTML,
                reply_markup=InlineKeyboardMarkup(kb),
            )
            return

        if data.startswith("mdl:r:"):
            if not self._is_admin(update):
                await query.answer("[AKSES DITOLAK] Penggantian model hanya diizinkan untuk Admin.", show_alert=True)
                return
            from monika.infrastructure.providers.runtime_model_registry import RuntimeModelRegistry

            role = data.split(":", 2)[2]
            task_roles_cfg = (self.settings or {}).get("llm", {}).get("task_roles", {})
            role_cfg = task_roles_cfg.get(role, {}) if isinstance(task_roles_cfg, dict) else {}
            catalog_cfg = (self.settings or {}).get("model_catalog", {})
            registry = RuntimeModelRegistry.get_instance()

            raw_candidates: list[str] = []
            active_override = registry.get_role_model(role, slot="primary")
            if active_override:
                raw_candidates.append(active_override)
            for slot in ("primary", "fallback_1", "fallback_2", "fallback_3"):
                slot_val = role_cfg.get(slot) if isinstance(role_cfg, dict) else None
                if isinstance(slot_val, str) and slot_val:
                    raw_candidates.append(slot_val)
            if isinstance(catalog_cfg, dict):
                raw_candidates.extend(str(m) for m in catalog_cfg.keys() if m)
            raw_candidates.extend(
                [
                    "gemini-3.8-flash",
                    "gemini-4-argon",
                    "gemini-2.5-pro",
                    "kev-4b",
                    "liquid-d1",
                    "mercury-decide",
                ]
            )

            models: list[str] = []
            seen_models: set[str] = set()
            for m in raw_candidates:
                if m in seen_models:
                    continue
                if len(f"mdl:s:{role}:{m}".encode("utf-8")) > 64:
                    continue
                seen_models.add(m)
                models.append(m)
                if len(models) >= 12:
                    break

            kb = [[InlineKeyboardButton(m, callback_data=f"mdl:s:{role}:{m}")] for m in models]
            kb.append([InlineKeyboardButton("« Batal", callback_data="mdl:menu")])
            await query.edit_message_text(
                f"Pilih <b>Model</b> untuk role <code>{role}</code>:",
                parse_mode=ParseMode.HTML,
                reply_markup=InlineKeyboardMarkup(kb),
            )
            return

        if data.startswith("mdl:s:"):
            if not self._is_admin(update):
                await query.answer("[AKSES DITOLAK] Penggantian model hanya diizinkan untuk Admin.", show_alert=True)
                return
            parts = data.split(":", 3)
            role = parts[2]
            model_name = parts[3]
            from monika.infrastructure.providers.runtime_model_registry import RuntimeModelRegistry

            RuntimeModelRegistry.get_instance().set_role_model(role, model_name, slot="primary")
            await query.edit_message_text(
                f"✅ <b>Model Berhasil Diganti</b>\nRole: <code>{role}</code>\nPrimary Model: <code>{model_name}</code>",
                parse_mode=ParseMode.HTML,
            )
            return

        if data == "mdl:reset_all":
            if not self._is_admin(update):
                await query.answer("[AKSES DITOLAK] Reset model hanya diizinkan untuk Admin.", show_alert=True)
                return
            from monika.infrastructure.providers.runtime_model_registry import RuntimeModelRegistry

            RuntimeModelRegistry.get_instance().clear_overrides()
            await query.edit_message_text(
                "♻️ Seluruh model override telah direset ke default settings.yaml.", parse_mode=ParseMode.HTML
            )
            return

        if data.startswith("confirm:") or data.startswith("approve:"):
            if not self._is_admin(update):
                await query.answer("[AKSES DITOLAK] Action confirmation only permitted for Admin.", show_alert=True)
                return
            action_id = data.split(":", 1)[1]

            from monika.domain.risk.approval_hub import ApprovalHub

            hub = ApprovalHub.get_instance()
            req = hub.get_request(action_id)
            if req:
                await query.edit_message_text(f"[MEMPROSES] Mengeksekusi via ApprovalHub [{action_id}]...")
                success, msg = await hub.approve(action_id, operator=f"tg_{user_id}")
                if success and req.request_type == "trade_proposal" and self.execution_service:
                    try:
                        trade = req.details or {}
                        symbol = req.symbol
                        action_type = (req.action_type or "").lower().strip()
                        lots = float(trade.get("lots") or trade.get("volume") or 0.0)

                        if action_type in ("close", "close_position", "exit", "flat"):
                            ticket = trade.get("ticket") or trade.get("mt5_ticket")
                            if ticket:
                                res = await self.execution_service.close_position_by_ticket(
                                    ticket=int(ticket),
                                    requested_by=f"tg_{user_id}",
                                    reason=f"Voice approval close #{ticket}",
                                    lots=lots if lots > 0 else None,
                                )
                                if res.get("success"):
                                    await query.edit_message_text(
                                        f"[BERHASIL] Posisi #{ticket} ({symbol}) berhasil ditutup."
                                    )
                                else:
                                    await query.edit_message_text(
                                        f"[GAGAL] Gagal menutup #{ticket}: {res.get('error', 'Unknown error')}"
                                    )
                            else:
                                res = await self.execution_service.close_positions_batch(
                                    filter_type="all",
                                    requested_by=f"tg_{user_id}",
                                    reason=f"Voice approval close symbol {symbol}",
                                    symbol=symbol if symbol and symbol != "ALL" else None,
                                )
                                closed = res.get("closed_tickets", [])
                                failed = res.get("failed_tickets", [])
                                if closed:
                                    await query.edit_message_text(
                                        f"[BERHASIL] Ditutup {len(closed)} posisi untuk {symbol}."
                                    )
                                elif failed:
                                    await query.edit_message_text(f"[GAGAL] Gagal menutup posisi: {res.get('errors')}")
                                else:
                                    await query.edit_message_text(f"[INFO] Tidak ada posisi terbuka untuk {symbol}.")
                            return

                        direction = action_type
                        if direction not in ("buy", "sell"):
                            await query.edit_message_text(
                                f"[GAGAL] Action type '{action_type}' tidak valid untuk eksekusi order."
                            )
                            return

                        if not math.isfinite(lots) or lots <= 0:
                            await query.edit_message_text(
                                "[DITOLAK] Volume lot tidak valid atau tidak ditentukan pada proposal order. Eksekusi dibatalkan."
                            )
                            return

                        effective_lots = lots
                        try:
                            sl = float(trade["stop_loss"]) if trade.get("stop_loss") is not None else None
                            tp = float(trade["take_profit"]) if trade.get("take_profit") is not None else None
                        except TypeError, ValueError:
                            sl = None
                            tp = None

                        if sl is None or not math.isfinite(sl) or sl <= 0.0:
                            await query.edit_message_text(
                                "[DITOLAK] Stop Loss (SL > 0) wajib ditentukan pada proposal voice order (Fail-Closed)."
                            )
                            return
                        if tp is not None and (not math.isfinite(tp) or tp <= 0.0):
                            await query.edit_message_text(
                                "[DITOLAK] Take Profit harus berupa angka finite positif (Fail-Closed)."
                            )
                            return
                        if tp is not None:
                            if direction == "buy" and tp <= sl:
                                await query.edit_message_text(
                                    "[DITOLAK] Pelanggaran geometri BUY: TP harus lebih tinggi dari SL (Fail-Closed)."
                                )
                                return
                            if direction == "sell" and tp >= sl:
                                await query.edit_message_text(
                                    "[DITOLAK] Pelanggaran geometri SELL: TP harus lebih rendah dari SL (Fail-Closed)."
                                )
                                return

                        from monika.infrastructure.database.db import get_session
                        from monika.infrastructure.database.models import AssetAnalysis

                        async with get_session() as session:
                            entry_zone_dict: dict[str, Any] = {"type": "market"}
                            if effective_lots > 0:
                                entry_zone_dict["lots"] = effective_lots
                                entry_zone_dict["lot_size"] = effective_lots
                            analysis = AssetAnalysis(
                                symbol=symbol,
                                generated_at=datetime.now(timezone.utc),
                                decision=direction,
                                confidence=0.85,
                                entry_zone=json.dumps(entry_zone_dict),
                                stop_loss=sl,
                                take_profit=tp,
                                rationale=f"Voice Note Approval Execution: {trade.get('transcript', '')}",
                            )
                            session.add(analysis)
                            await session.flush()
                            exec_kwargs = {}
                            if effective_lots > 0:
                                exec_kwargs["lots"] = effective_lots
                                exec_kwargs["lot_size"] = effective_lots
                            res = await self.execution_service.execute_analysis(session, analysis, **exec_kwargs)
                            if res.executed:
                                await query.edit_message_text(
                                    f"[BERHASIL] Order {res.decision.upper()} {res.executed_lots} lot {res.symbol} berhasil dieksekusi!\n"
                                    f"Harga: {res.executed_price} | Ticket: #{res.mt5_ticket}"
                                )
                            else:
                                reasons = "; ".join(res.risk_rejection_reasons) or res.mt5_error or "Ditolak RiskGate"
                                await query.edit_message_text(f"[GAGAL] Order diblokir RiskGate: {reasons}")
                    except Exception as exec_err:
                        logger.error(f"[Bot] Failed to execute approved voice order: {exec_err}", exc_info=True)
                        await query.edit_message_text(f"[PERINGATAN] Approval sukses tetapi eksekusi gagal: {exec_err}")
                else:
                    await query.edit_message_text(f"{'[BERHASIL]' if success else '[GAGAL]'} {msg}")
                return

            agent = await self._resolve_action_agent(user_id, action_id, query)
            if not agent:
                if action_id.isdigit() and self.execution_service:
                    await query.edit_message_text(f"[MEMPROSES] Mengeksekusi analisis #{action_id}...")
                    try:
                        res = await self.execution_service.execute_by_analysis_id(int(action_id))
                        await query.edit_message_text(
                            f"[BERHASIL] {res.summary() if hasattr(res, 'summary') else str(res)}"
                        )
                    except Exception as exec_err:
                        await query.edit_message_text(f"[GAGAL] Gagal eksekusi #{action_id}: {exec_err}")
                    return
                await query.edit_message_text("[GAGAL] Sesi tidak ditemukan.")
                return
            await query.edit_message_text("[MEMPROSES] Mengeksekusi...")
            success, msg = await agent.confirm_action(action_id)
            await query.edit_message_text(msg)
            return

        if data.startswith("allow_session:"):
            if not self._is_admin(update):
                await query.answer("[AKSES DITOLAK] Session authorization only permitted for Admin.", show_alert=True)
                return
            action_id = data.split(":", 1)[1]
            agent = await self._resolve_action_agent(user_id, action_id, query)
            if not agent:
                if action_id.isdigit() and self.execution_service:
                    await query.edit_message_text(f"[MEMPROSES] Mengeksekusi analisis #{action_id}...")
                    try:
                        res = await self.execution_service.execute_by_analysis_id(int(action_id))
                        await query.edit_message_text(
                            f"[BERHASIL] {res.summary() if hasattr(res, 'summary') else str(res)}"
                        )
                    except Exception as exec_err:
                        await query.edit_message_text(f"[GAGAL] Gagal eksekusi #{action_id}: {exec_err}")
                    return
                await query.edit_message_text("[GAGAL] Sesi tidak ditemukan.")
                return
            await query.edit_message_text("[MEMPROSES] Mengeksekusi dan mengaktifkan izin sesi (4h)...")
            success, msg = await agent.approve_for_session(action_id)
            await query.edit_message_text(msg)
            return

        if data.startswith("reject:"):
            if not self._is_admin(update):
                await query.answer("[AKSES DITOLAK] Action rejection only permitted for Admin.", show_alert=True)
                return
            action_id = data.split(":", 1)[1]

            from monika.domain.risk.approval_hub import ApprovalHub

            hub = ApprovalHub.get_instance()
            if hub.get_request(action_id):
                success, msg = await hub.reject(action_id, operator=f"tg_{user_id}", reason="Dibatalkan via Telegram")
                await query.edit_message_text(f"[GAGAL] Permintaan [{action_id}] telah dibatalkan.")
                return

            agent = await self._resolve_action_agent(user_id, action_id, query)
            if not agent:
                if action_id.isdigit():
                    from sqlalchemy import update as sql_update

                    from monika.infrastructure.database.db import get_session
                    from monika.infrastructure.database.models import ActivityLog, AssetAnalysis, PaperTradeRecord

                    async with get_session() as session:
                        session.add(
                            ActivityLog(
                                category="trading",
                                description=f"Trade proposal #{action_id} REJECTED by admin via Telegram inline button",
                                actor="telegram_admin",
                            )
                        )
                        try:
                            await session.execute(
                                sql_update(AssetAnalysis)
                                .where(AssetAnalysis.id == int(action_id))
                                .values(
                                    execution_status="rejected", execution_notes="Rejected via Telegram inline button"
                                )
                            )
                            await session.execute(
                                sql_update(PaperTradeRecord)
                                .where(PaperTradeRecord.analysis_id == int(action_id))
                                .where(PaperTradeRecord.status == "open")
                                .values(
                                    status="closed",
                                    closed_at=datetime.now(timezone.utc),
                                    exit_reason="rejected_by_admin",
                                    pnl_pct=0.0,
                                    pnl_pct_num=Decimal("0.0000"),
                                )
                            )
                        except Exception:
                            pass
                        await session.commit()
                    await query.edit_message_text(f"[GAGAL] Analisis #{action_id} ditolak.")
                    return
                await query.edit_message_text("[GAGAL] Sesi tidak ditemukan.")
                return
            msg = await agent.reject_action(action_id)
            await query.edit_message_text(f"[GAGAL] {msg}")
            return

        await query.edit_message_text("[?] Callback tidak dikenali.")

    # ------------------------------------------------------------------
    # Data builders (read-only DB queries)
    # ------------------------------------------------------------------


__all__ = ["TelegramCallbackHandlerMixin"]
