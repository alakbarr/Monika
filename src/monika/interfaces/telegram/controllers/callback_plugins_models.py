"""
Plugin Marketplace & Runtime Model Switching Callback Sub-Controllers for Telegram.
"""

from __future__ import annotations

import asyncio
import html
from typing import Any

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode


async def handle_plugin_callback(bot: Any, update: Update, query: Any, data: str) -> None:
    from monika.application.plugins.engine.installer import (
        get_community_catalog,
        list_all_plugins_status,
        run_pip_install,
        toggle_plugin_state,
        validate_package_spec,
    )

    if data == "plg:ref":
        plugins = list_all_plugins_status()
        text = bot._build_plugins_text(plugins)
        markup = bot._build_plugins_keyboard(plugins)
        try:
            await query.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=markup)
        except Exception:
            import logging as _logging

            _logging.getLogger("monika.suppressed").debug("suppressed")
        return

    if data == "plg:cat":
        catalog = get_community_catalog()
        lines = ["[MODUL] <b>KATALOG MARKETPLACE PLUG-IN MONIKA</b>\n"]
        kb = []
        for idx, item in enumerate(catalog):
            lines.append(
                f"• <b>{html.escape(str(item['name']))}</b> (<code>{html.escape(str(item['package']))}</code>)\n"
                f"  <i>{html.escape(str(item['description']))}</i>\n"
            )
            kb.append([InlineKeyboardButton(f"[TERIMA] Install {item['name'][:20]}", callback_data=f"plg:inst:{idx}")])
        kb.append([InlineKeyboardButton("[PLUGIN] Plugins Terpasang", callback_data="plg:ref")])
        try:
            await query.edit_message_text(
                "\n".join(lines), parse_mode=ParseMode.HTML, reply_markup=InlineKeyboardMarkup(kb)
            )
        except Exception:
            import logging as _logging

            _logging.getLogger("monika.suppressed").debug("suppressed")
        return

    if data.startswith("plg:t:"):
        if not bot._is_admin(update):
            await query.answer("[AKSES DITOLAK] Hanya Admin yang berhak mengubah status plugin.", show_alert=True)
            return
        plugin_id = data.split(":", 2)[2]
        plugins = {p["id"]: p for p in list_all_plugins_status()}
        if plugin_id in plugins:
            p = plugins[plugin_id]
            if not p.get("can_toggle", True):
                await query.answer("[PERINGATAN] Komponen inti (core) tidak dapat dinonaktifkan.", show_alert=True)
                return
            new_state = not p["enabled"]
            toggle_plugin_state(plugin_id, p["category"], new_state)
            await query.answer(f"{'[AKTIF] Diaktifkan' if new_state else '[NONAKTIF] Dinonaktifkan'}: {plugin_id}")
            new_plugins = list_all_plugins_status()
            try:
                await query.edit_message_text(
                    bot._build_plugins_text(new_plugins),
                    parse_mode=ParseMode.HTML,
                    reply_markup=bot._build_plugins_keyboard(new_plugins),
                )
            except Exception:
                import logging as _logging

                _logging.getLogger("monika.suppressed").debug("suppressed")
        else:
            await query.answer(f"Plugin {plugin_id} tidak ditemukan.")
        return

    if data.startswith("plg:inst:"):
        if not bot._is_admin(update):
            await query.answer("[AKSES DITOLAK] Hanya Admin yang berhak menginstall plugin.", show_alert=True)
            return
        pkg_arg = data.split(":", 2)[2]
        catalog = get_community_catalog()
        if pkg_arg.isdigit() and int(pkg_arg) < len(catalog):
            pkg = catalog[int(pkg_arg)]["package"]
        else:
            pkg = pkg_arg

        valid, err = validate_package_spec(pkg)
        if not valid:
            await query.edit_message_text(
                f"[GAGAL] <b>Validasi Paket Ditolak:</b>\n{html.escape(str(err))}", parse_mode=ParseMode.HTML
            )
            return

        safe_pkg = html.escape(str(pkg))
        await query.answer(f"Memulai instalasi {pkg}...", show_alert=False)
        await query.edit_message_text(
            f"[MEMPROSES] <b>Sedang menginstall via pip:</b> <code>{safe_pkg}</code>...\n<i>Mohon tunggu sebentar...</i>",
            parse_mode=ParseMode.HTML,
        )

        success, out = await asyncio.to_thread(run_pip_install, pkg)
        safe_out = html.escape(str(out)[-300:])
        res_text = (
            f"[BERHASIL] <b>Instalasi Berhasil:</b> <code>{safe_pkg}</code>\n\n<pre>{safe_out}</pre>"
            if success
            else f"[GAGAL] <b>Instalasi Gagal:</b> <code>{safe_pkg}</code>\n\n<pre>{safe_out}</pre>"
        )
        kb = [[InlineKeyboardButton("[PLUGIN] Kembali ke Plugins", callback_data="plg:ref")]]
        await query.edit_message_text(res_text, parse_mode=ParseMode.HTML, reply_markup=InlineKeyboardMarkup(kb))


async def handle_model_callback(bot: Any, update: Update, query: Any, data: str) -> None:
    if not bot._is_admin(update):
        await query.answer("[AKSES DITOLAK] Penggantian model hanya diizinkan untuk Admin.", show_alert=True)
        return
    from monika.application.services.telegram_command_service import TelegramCommandService

    if data == "mdl:menu":
        role_labels = [
            ("chat_telegram", "Chat Bot Assistant"),
            ("general", "General Assistant"),
            ("devops", "DevOps / Coding"),
            ("debate_judge", "Debate Judge"),
            ("debate_bull", "Bull Specialist"),
            ("debate_bear", "Bear Specialist"),
            ("macro_analyst", "Macro Analyst"),
        ]
        task_roles_cfg = (bot.settings or {}).get("llm", {}).get("task_roles", {})
        overrides = TelegramCommandService.get_runtime_model_registry().get_all_overrides()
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
        role = data.split(":", 2)[2]
        task_roles_cfg = (bot.settings or {}).get("llm", {}).get("task_roles", {})
        role_cfg = task_roles_cfg.get(role, {}) if isinstance(task_roles_cfg, dict) else {}
        catalog_cfg = (bot.settings or {}).get("model_catalog", {})
        registry = TelegramCommandService.get_runtime_model_registry()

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
            ["gemini-3.8-flash", "gemini-4-argon", "gemini-2.5-pro", "kev-4b", "liquid-d1", "mercury-decide"]
        )

        models: list[str] = []
        seen_models: set[str] = set()
        for m in raw_candidates:
            if m in seen_models or len(f"mdl:s:{role}:{m}".encode("utf-8")) > 64:
                continue
            seen_models.add(m)
            models.append(m)
            if len(models) >= 12:
                break

        kb = [[InlineKeyboardButton(m, callback_data=f"mdl:s:{role}:{m}")] for m in models]
        kb.append([InlineKeyboardButton("« Batal", callback_data="mdl:menu")])
        await query.edit_message_text(
            f"Pilih <b>Model</b> untuk role <code>{html.escape(role)}</code>:",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup(kb),
        )
        return

    if data.startswith("mdl:s:"):
        parts = data.split(":", 3)
        role = parts[2]
        model_name = parts[3]
        TelegramCommandService.get_runtime_model_registry().set_role_model(role, model_name, slot="primary")
        await query.edit_message_text(
            f"✅ <b>Model Berhasil Diganti</b>\nRole: <code>{html.escape(role)}</code>\n"
            f"Primary Model: <code>{html.escape(model_name)}</code>",
            parse_mode=ParseMode.HTML,
        )
        return

    if data == "mdl:reset_all":
        TelegramCommandService.get_runtime_model_registry().clear_overrides()
        await query.edit_message_text(
            "♻️ Seluruh model override telah direset ke default settings.yaml.", parse_mode=ParseMode.HTML
        )
