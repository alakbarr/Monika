"""
Model Routing, Skills, Plugin Management, Memory Vault, Strategies, and Profile Controllers.
"""

from __future__ import annotations

import asyncio
import html
import logging
from typing import Any

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ChatAction, ParseMode
from telegram.ext import ContextTypes

from monika.interfaces.telegram.controllers.common import (
    authorized_admin_only,
)

logger = logging.getLogger(__name__)


@authorized_admin_only
async def cmd_model(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """Interactive model routing inspection and hot-swapping (/model)."""
    if not update.message:
        return
    await update.message.chat.send_action(ChatAction.TYPING)
    try:
        from monika.application.services.telegram_command_service import TelegramCommandService
        from monika.core.config.settings import get_settings

        registry = TelegramCommandService.get_runtime_model_registry()
        args = ctx.args or []

        if not args or args[0].lower() == "list":
            settings = get_settings()
            task_roles = settings.get("llm", {}).get("task_roles", {})
            overrides = registry.get_all_overrides()

            lines = ["<b>● MODEL ROUTING &amp; TASK ROLES</b>\n"]
            for r in sorted(set(list(task_roles.keys()) + list(overrides.keys()))):
                cfg_role = task_roles.get(r, {})
                def_primary = cfg_role.get("primary", "unknown") if isinstance(cfg_role, dict) else str(cfg_role)
                def_fallback = cfg_role.get("fallback_1", "-") if isinstance(cfg_role, dict) else "-"
                ovr = overrides.get(r, {})
                cur_primary = ovr.get("primary", def_primary)
                cur_fallback = ovr.get("fallback_1", def_fallback)
                marker = "▸" if ovr else "•"
                lines.append(
                    f"{marker} <b>{html.escape(str(r))}</b>:\n"
                    f"  Primary: <code>{html.escape(str(cur_primary))}</code>\n"
                    f"  Fallback: <code>{html.escape(str(cur_fallback))}</code>"
                )
            lines.append(
                "\n<b>Usage:</b>\n"
                "• <code>/model set &lt;role&gt; &lt;model_name&gt; [primary|fallback_1]</code>\n"
                "• <code>/model reset [role]</code>"
            )
            kb = [
                [
                    InlineKeyboardButton("Switch Role Model", callback_data="mdl:menu"),
                    InlineKeyboardButton("Reset Overrides", callback_data="mdl:reset_all"),
                ]
            ]
            await update.message.reply_text(
                "\n".join(lines), parse_mode=ParseMode.HTML, reply_markup=InlineKeyboardMarkup(kb)
            )
            return

        subcmd = args[0].lower()
        if subcmd == "set" and len(args) >= 3:
            role = args[1].strip()
            model_name = args[2].strip()
            slot = args[3].strip().lower() if len(args) > 3 else "primary"
            if slot not in ("primary", "fallback_1", "fallback_2"):
                slot = "primary"
            registry.set_role_model(role, model_name, slot=slot)
            await update.message.reply_text(
                f"<b>● MODEL HOT-SWAPPED</b>\nRole: <code>{html.escape(role)}</code>\n"
                f"Slot: <code>{html.escape(slot)}</code>\nModel: <code>{html.escape(model_name)}</code>",
                parse_mode=ParseMode.HTML,
            )
        elif subcmd == "reset":
            role = args[1].strip() if len(args) > 1 else None
            registry.clear_overrides(role)
            target_desc = f"role '{html.escape(role)}'" if role else "all roles"
            await update.message.reply_text(
                f"<b>● MODEL OVERRIDES RESET</b>\nRestored {target_desc} to default settings.yaml configuration.",
                parse_mode=ParseMode.HTML,
            )
        else:
            await update.message.reply_text(
                "Invalid format. Usage:\n"
                "• <code>/model</code> (list all roles)\n"
                "• <code>/model set &lt;role&gt; &lt;model&gt; [slot]</code>\n"
                "• <code>/model reset [role]</code>",
                parse_mode=ParseMode.HTML,
            )
    except Exception as exc:
        logger.error(f"Error handling /model command: {exc}", exc_info=True)
        await update.message.reply_text(f"Error evaluating /model: {exc}")


async def cmd_skills(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    if not bot._is_authorized(update):
        return await bot._reject_unauthorized(update)
    try:
        from monika.application.skills.loader import list_skills

        all_s = list_skills()
        playbooks = [s for s in all_s if "playbook" in s.lower() or s.startswith("alpha_")]
        core = [s for s in all_s if s not in playbooks]
        lines = [
            f"<b>● AUTONOMOUS SKILLS &amp; PLAYBOOKS ({len(all_s)} Total)</b>\n",
            f"<b>Core Prompt Skills ({len(core)})</b>",
        ]
        for s in core[:8]:
            lines.append(f"• <code>{html.escape(str(s))}</code>")
        if len(core) > 8:
            lines.append(f"<i>...and {len(core) - 8} more</i>")
        lines.append(f"\n<b>Playbook Strategies ({len(playbooks)})</b>")
        for p in playbooks[:8]:
            lines.append(f"• <code>{html.escape(str(p))}</code>")
        if len(playbooks) > 8:
            lines.append(f"<i>...and {len(playbooks) - 8} more</i>")
        await update.message.reply_text("\n".join(lines), parse_mode=ParseMode.HTML)
    except Exception as e:
        logger.error(f"Error listing skills: {e}", exc_info=True)
        await update.message.reply_text(f"Failed to load skills list: {e}")


async def cmd_plugins(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    if not bot._is_authorized(update):
        return await bot._reject_unauthorized(update)
    try:
        from monika.application.plugins.engine.installer import list_all_plugins_status

        plugins = list_all_plugins_status()
        if not plugins:
            await update.message.reply_text("No plugin modules are currently registered.")
            return
        text = bot._build_plugins_text(plugins)
        markup = bot._build_plugins_keyboard(plugins)
        await update.message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=markup)
    except Exception as e:
        logger.error(f"Error listing plugins in Telegram: {e}", exc_info=True)
        await update.message.reply_text(f"Failed to load plugin status: {e}")


async def cmd_plugin_catalog(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    if not bot._is_authorized(update):
        return await bot._reject_unauthorized(update)
    try:
        from monika.application.plugins.engine.installer import get_community_catalog

        catalog = get_community_catalog()
        lines = ["<b>● MONIKA PLUGIN MARKETPLACE CATALOG</b>\n"]
        kb = []
        for idx, item in enumerate(catalog):
            lines.append(
                f"• <b>{html.escape(str(item['name']))}</b> (<code>{html.escape(str(item['package']))}</code>)\n"
                f"  <i>{html.escape(str(item['description']))}</i>\n"
            )
            kb.append([InlineKeyboardButton(f"Install {item['name'][:20]}", callback_data=f"plg:inst:{idx}")])
        kb.append([InlineKeyboardButton("Installed Plugins", callback_data="plg:ref")])
        await update.message.reply_text(
            "\n".join(lines), parse_mode=ParseMode.HTML, reply_markup=InlineKeyboardMarkup(kb)
        )
    except Exception as e:
        logger.error(f"Error viewing plugin catalog: {e}", exc_info=True)
        await update.message.reply_text(f"Failed to load plugin catalog: {e}")


@authorized_admin_only
async def cmd_plugin_install(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    if not ctx.args:
        await update.message.reply_text(
            "Usage: <code>/plugin_install &lt;package_name&gt;</code>\nExample: <code>/plugin_install monika-plugin-deepseek</code>",
            parse_mode=ParseMode.HTML,
        )
        return

    pkg = ctx.args[0].strip()
    from monika.application.plugins.engine.installer import run_pip_install, validate_package_spec

    valid, err = validate_package_spec(pkg)
    if not valid:
        await update.message.reply_text(
            f"<b>Package Validation Rejected:</b>\n{html.escape(str(err))}", parse_mode=ParseMode.HTML
        )
        return

    safe_pkg = html.escape(pkg)
    msg = await update.message.reply_text(
        f"<b>Installing plugin via pip:</b> <code>{safe_pkg}</code>...\n<i>Please wait...</i>",
        parse_mode=ParseMode.HTML,
    )
    success, out = await asyncio.to_thread(run_pip_install, pkg)
    status_word = "Complete" if success else "Failed"
    tail_out = html.escape(out[-400:] if len(out) > 400 else out)
    await msg.edit_text(
        f"<b>● Installation {status_word}:</b> <code>{safe_pkg}</code>\n\n<pre>{tail_out}</pre>",
        parse_mode=ParseMode.HTML,
    )


@authorized_admin_only
async def cmd_plugin_uninstall(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    if not ctx.args:
        await update.message.reply_text(
            "Usage: <code>/plugin_uninstall &lt;package_name&gt;</code>", parse_mode=ParseMode.HTML
        )
        return

    pkg = ctx.args[0].strip()
    from monika.application.plugins.engine.installer import run_pip_uninstall, validate_package_spec

    valid, err = validate_package_spec(pkg, require_catalog=False, require_integrity=False)
    if not valid:
        await update.message.reply_text(
            f"<b>Package Validation Rejected:</b>\n{html.escape(str(err))}", parse_mode=ParseMode.HTML
        )
        return

    safe_pkg = html.escape(pkg)
    msg = await update.message.reply_text(
        f"<b>Uninstalling package via pip:</b> <code>{safe_pkg}</code>...", parse_mode=ParseMode.HTML
    )
    success, _out = await asyncio.to_thread(run_pip_uninstall, pkg)
    await msg.edit_text(
        f"<b>● Uninstall {'Complete' if success else 'Failed'}:</b> <code>{safe_pkg}</code>",
        parse_mode=ParseMode.HTML,
    )


@authorized_admin_only
async def cmd_plugin_toggle(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    if not ctx.args:
        await update.message.reply_text(
            "Usage: <code>/plugin_toggle &lt;plugin_id&gt;</code>", parse_mode=ParseMode.HTML
        )
        return

    plugin_id = ctx.args[0].strip()
    from monika.application.plugins.engine.installer import list_all_plugins_status, toggle_plugin_state

    plugins = {p["id"]: p for p in list_all_plugins_status()}
    if plugin_id in plugins:
        p = plugins[plugin_id]
        if not p["can_toggle"]:
            await update.message.reply_text("Core components cannot be disabled.")
            return
        new_state = not p["enabled"]
        _ok, res_msg = toggle_plugin_state(plugin_id, p["category"], new_state)
        await update.message.reply_text(f"{'● Enabled' if new_state else '○ Disabled'}: {res_msg}")
    else:
        await update.message.reply_text(
            f"Plugin <code>{html.escape(plugin_id)}</code> was not found.", parse_mode=ParseMode.HTML
        )


async def cmd_memory(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    if not bot._is_authorized(update):
        return await bot._reject_unauthorized(update)

    query = " ".join(ctx.args).strip() if ctx.args else ""
    from monika.application.services.telegram_command_service import TelegramCommandService

    try:
        reflections = await TelegramCommandService.search_memory_reflections(query)
        if not reflections:
            await update.message.reply_text("No matching memory reflections recorded yet.")
            return

        lines = [f"<b>● AUTONOMOUS MEMORY VAULT ({len(reflections)} Recent)</b>\n"]
        for r in reflections:
            marker = "▲" if (r.outcome_pnl_usd or 0) > 0 else "▼"
            pnl_val = r.outcome_pnl_usd
            pnl_str = (
                (f"+${pnl_val:,.2f}" if pnl_val >= 0 else f"-${abs(pnl_val):,.2f}") if pnl_val is not None else "N/A"
            )
            lesson_snippet = r.specific_lesson or (
                r.reflection_text[:120] if r.reflection_text else "No lesson recorded."
            )
            safe_sym = html.escape(str(r.symbol or ""))
            safe_dec = html.escape(str(r.decision or "").upper())
            safe_lesson = html.escape(lesson_snippet or "")
            lines.append(
                f"{marker} <b>[{safe_sym}]</b> {safe_dec} · PnL: <code>{pnl_str}</code>\n  <i>{safe_lesson}</i>\n"
            )
        await update.message.reply_text("\n".join(lines), parse_mode=ParseMode.HTML)
    except Exception as e:
        logger.error(f"Error retrieving memory: {e}", exc_info=True)
        await update.message.reply_text(f"Failed to read memory vault: {e}")
