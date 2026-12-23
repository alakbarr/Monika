"""
Callback Query Dispatcher for Telegram Inline Keyboards.
"""

from __future__ import annotations

import html
import logging
from typing import Any

from telegram import Message, Update
from telegram.ext import ContextTypes

from monika.interfaces.telegram.controllers.admin_missions import handle_mission_callback
from monika.interfaces.telegram.controllers.callback_execution import (
    handle_approval_callback,
    handle_position_callback,
    handle_trade_action_callback,
)
from monika.interfaces.telegram.controllers.callback_plugins_models import (
    handle_model_callback,
    handle_plugin_callback,
)
from monika.interfaces.telegram.controllers.common import consume_nonce

logger = logging.getLogger(__name__)


async def handle_callback_query(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query:
        return
    await query.answer()

    if not bot._is_authorized(update):
        await query.edit_message_text("Access denied: Unauthorized.")
        return

    user_id = update.effective_user.id if update.effective_user else 0
    data = query.data or ""

    if data == "cancel":
        await query.edit_message_text("Action cancelled.")
        return

    if data.startswith("cmd:"):
        cmd_target = data.split(":", 1)[1]
        handler_method = getattr(bot, f"_cmd_{cmd_target}", None)
        if handler_method:
            if update.message is None and isinstance(query.message, Message):
                update.message = query.message
            await handler_method(update, ctx)
        else:
            await query.edit_message_text(f"Command /{cmd_target} is not available via shortcut.")
        return

    if data.startswith("closeall:confirm:"):
        if not bot._is_admin(update):
            await query.answer("Access denied: Portfolio liquidation is restricted to Admins.", show_alert=True)
            return
        ok, _stored, err = consume_nonce(bot, data.split(":", 2)[2], user_id)
        if not ok:
            await query.edit_message_text(err)
            return
        await query.edit_message_text("Closing all open positions...")
        if bot.execution_service:
            if hasattr(bot.execution_service, "close_all_positions"):
                result = await bot.execution_service.close_all_positions(comment="TG:CloseAll")
            elif hasattr(bot.execution_service, "kill_switch"):
                result = await bot.execution_service.kill_switch("Telegram /closeall command")
            else:
                result = {"status": "error", "message": "Method close_all_positions not available"}
            await query.edit_message_text(
                f"Close All complete: {result.get('closed', 0)}/{result.get('total', 0)} position(s) closed."
            )
        else:
            await query.edit_message_text("ExecutionService is not connected.")
        return

    if data.startswith("unsuspend_all:confirm:"):
        if not bot._is_admin(update):
            await query.answer("Access denied: Unsuspend is restricted to Admins.", show_alert=True)
            return
        ok, _stored, err = consume_nonce(bot, data.split(":", 2)[2], user_id)
        if not ok:
            await query.edit_message_text(err)
            return
        from monika.application.services.telegram_command_service import TelegramCommandService

        cleared = await TelegramCommandService.unsuspend_all(settings=bot.settings)
        if cleared:
            await query.edit_message_text(f"Lifted trading suspensions for all symbols: {', '.join(cleared)}")
        else:
            await query.edit_message_text("No symbols are currently suspended.")
        return

    if data.startswith("profile:confirm:"):
        if not bot._is_admin(update):
            await query.answer("Access denied: Strategy profile changes are restricted to Admins.", show_alert=True)
            return
        ok, stored, err = consume_nonce(bot, data.split(":", 2)[2], user_id)
        if not ok or stored is None:
            await query.edit_message_text(err)
            return
        profile_id = str(stored.get("profile_id") or "")
        raw_dm = stored.get("decision_mode")

        from monika.application.services.config_management_service import ConfigManagementService
        from monika.application.services.telegram_command_service import TelegramCommandService
        from monika.core.config._profile_mode_preserve import (
            normalize_decision_mode,
            resolve_preserved_decision_mode,
        )
        from monika.core.config.settings import load_settings
        from monika.core.config.strategy_profiles import DecisionMode, StrategyProfileService

        curr_settings = (
            bot.settings
            if hasattr(bot, "settings") and isinstance(bot.settings, dict) and bot.settings
            else load_settings()
        )
        explicit_dm: DecisionMode | None = normalize_decision_mode(raw_dm)
        dm_override: DecisionMode | None = resolve_preserved_decision_mode(
            curr_settings,
            explicit_mode=explicit_dm,
        )

        written = StrategyProfileService.apply_profile(
            profile_id,
            decision_mode_override=dm_override,
            preserve_paper_trading=True,
            publish_reload=True,
        )
        updated_settings = load_settings(str(written))
        if hasattr(bot, "settings") and isinstance(bot.settings, dict):
            bot.settings.clear()
            bot.settings.update(updated_settings)
        reloaded = ConfigManagementService.reload_runtime_components(updated_settings)
        await TelegramCommandService.record_system_activity(
            "system",
            f"Strategy profile '{profile_id}' confirmed via Telegram (reloaded={reloaded})",
            actor="telegram_admin",
        )
        eff_dm = dm_override or updated_settings.get("trading", {}).get("decision_mode", "quant_profile")
        await query.edit_message_text(
            f"Strategy profile '{profile_id}' applied (mode={eff_dm}, paper/live preserved, reloaded={reloaded})."
        )
        return

    if data.startswith("override:confirm:"):
        if not bot._is_admin(update):
            await query.answer("Access denied: Risk overrides are restricted to Admins.", show_alert=True)
            return
        ok, stored, err = consume_nonce(bot, data.split(":", 2)[2], user_id)
        if not ok or stored is None:
            await query.edit_message_text(err)
            return
        updated_fields = stored.get("updated_fields", {})
        param = stored.get("param", "")
        from monika.application.services.telegram_command_service import TelegramCommandService

        try:
            await TelegramCommandService.apply_risk_override(
                payload_dict=updated_fields,
                reason=f"Risk override confirmed via Telegram: {updated_fields if param != 'reset' else 'RESET'}",
                settings=bot.settings if isinstance(getattr(bot, "settings", None), dict) else None,
                reset=(param == "reset"),
            )
        except Exception as val_err:
            await query.edit_message_text(f"Override rejected: {val_err}")
            return
        await query.edit_message_text(
            f"Risk parameter override applied and hot-reloaded: {updated_fields if param != 'reset' else 'RESET ALL'}"
        )
        return

    if data.startswith("plg:"):
        await handle_plugin_callback(bot, update, query, data)
        return

    if data.startswith("fallback:"):
        if not bot._is_admin(update):
            await query.answer("Access denied: Fallback approval is restricted to Admins.", show_alert=True)
            return
        parts = data.split(":")
        action = parts[1]
        fallback_id = parts[2] if len(parts) >= 3 else None
        if not hasattr(bot, "_fallback_events") or fallback_id not in bot._fallback_events:
            await query.edit_message_text("This fallback request has expired or was already answered.")
            return
        tg_event = bot._fallback_events[fallback_id]
        tg_result = bot._fallback_results[fallback_id]
        if tg_event.is_set():
            await query.edit_message_text("This fallback request has expired or was answered from the terminal.")
            return
        if action == "once":
            tg_result["approved"] = True
            tg_result["always"] = False
            await query.edit_message_text("Fallback approved (this cycle only).")
        elif action == "always":
            tg_result["approved"] = True
            tg_result["always"] = True
            await query.edit_message_text("Fallback approved permanently.")
        elif action == "reject":
            tg_result["approved"] = False
            tg_result["always"] = False
            await query.edit_message_text("Fallback declined.")
        tg_event.set()
        bot._fallback_events.pop(fallback_id, None)
        bot._fallback_results.pop(fallback_id, None)
        return

    if data.startswith("pause:confirm"):
        if not bot._is_admin(update):
            await query.answer("Access denied: Pause command is restricted to Admins.", show_alert=True)
            return
        parts = data.split(":")
        nonce = parts[2] if len(parts) >= 3 else ""
        ok, entry, err = consume_nonce(bot, nonce, user_id)
        if not ok or entry is None:
            await query.edit_message_text(err)
            return
        reason = entry.get("reason", "Paused via Telegram")
        duration_hours = entry.get("duration_hours")
        duration_desc = entry.get("duration_desc", "")
        from monika.application.services.telegram_command_service import TelegramCommandService

        await TelegramCommandService.pause_trading(
            settings=bot.settings,
            execution_service=getattr(bot, "execution_service", None),
            reason=reason,
            duration_hours=duration_hours,
        )
        dur_msg = f"\nDuration: {duration_desc} (auto-resume active)" if duration_desc else ""
        await query.edit_message_text(f"Trading paused.\nReason: {html.escape(str(reason))}{dur_msg}")
        return

    if data.startswith("killswitch:confirm"):
        if not bot._is_admin(update):
            await query.answer("Access denied: Kill Switch is restricted to Admins.", show_alert=True)
            return
        parts = data.split(":")
        nonce = parts[2] if len(parts) >= 3 else ""
        ok, _entry, err = consume_nonce(bot, nonce, user_id)
        if not ok:
            await query.edit_message_text(err)
            return
        await query.edit_message_text("Executing emergency kill switch...")
        from monika.application.services.telegram_command_service import TelegramCommandService

        result = await TelegramCommandService.trigger_emergency_kill_callback(bot.execution_service)
        if result is not None:
            await query.edit_message_text(
                f"Kill switch complete.\nClosed: {result['closed']}/{result['total']} position(s)."
            )
        else:
            await query.edit_message_text("Kill switch latched in database. ExecutionService is not connected.")
        return

    if await handle_mission_callback(bot, update, query, user_id, data):
        return
    if await handle_position_callback(bot, update, query, data):
        return
    if await handle_approval_callback(bot, update, query, user_id, data):
        return
    if data.startswith("mdl:"):
        await handle_model_callback(bot, update, query, data)
        return
    if await handle_trade_action_callback(bot, update, query, user_id, data):
        return

    await query.edit_message_text("Unrecognized callback action.")
