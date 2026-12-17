"""
Operator Administration, Counterfactual, Chat Export, Backup, Playbooks, and Cron Handlers.
"""

from __future__ import annotations

import html
import io
import json
import logging
from typing import Any, List, Tuple

from telegram import Update
from telegram.constants import ChatAction, ParseMode
from telegram.ext import ContextTypes

from monika.core.streaming.markup_sanitizer import render_unicode_table, sanitize_telegram_html
from monika.interfaces.telegram.controllers.common import authorized_admin_only, resolve_telegram_chat_scope

logger = logging.getLogger(__name__)


def parse_cron_add_args(args: List[str]) -> Tuple[str, str, str]:
    """Parse `/cron add <name> <cron_expr> <prompt>`, supporting 5-field cron expressions."""
    name = args[1].strip()
    if len(args) >= 8 and not args[2].startswith("@") and " " not in args[2]:
        expr = " ".join(args[2:7]).strip()
        prompt = " ".join(args[7:]).strip()
    else:
        expr = args[2].strip()
        prompt = " ".join(args[3:]).strip()
    return name, expr, prompt


async def cmd_counterfactual(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    if not bot._is_authorized(update):
        return await bot._reject_unauthorized(update)
    await update.message.chat.send_action(ChatAction.TYPING)
    args = ctx.args or []
    if not args or not args[0].isdigit():
        await update.message.reply_text(
            "Usage: <code>/counterfactual &lt;trade_id&gt; [sl_pips_delta] [tp_pips_delta]</code>\n"
            "Example: <code>/counterfactual 123 10.0</code> (simulate widening SL by 10 pips)",
            parse_mode=ParseMode.HTML,
        )
        return
    try:
        trade_id = int(args[0])
        sl_delta = float(args[1]) if len(args) > 1 else 10.0
        tp_delta = float(args[2]) if len(args) > 2 else 0.0
        from monika.application.services.telegram_command_service import TelegramCommandService

        res = await TelegramCommandService.simulate_counterfactual(trade_id, sl_delta, tp_delta)
        if res.get("status") == "error":
            await update.message.reply_text(f"Counterfactual error: {res.get('message')}")
            return
        orig = res.get("original", {})
        cf = res.get("counterfactual", {})
        cf_pnl_diff = cf.get("pnl_diff")
        orig_pnl = f"${orig['pnl']:.2f}" if orig.get("pnl") is not None else "N/A"
        est_pnl = f"${cf['estimated_pnl']:.2f}" if cf.get("estimated_pnl") is not None else "N/A"
        pnl_diff = (
            (f"+${cf_pnl_diff:.2f}" if cf_pnl_diff >= 0 else f"-${abs(cf_pnl_diff):.2f}")
            if cf_pnl_diff is not None
            else "N/A"
        )
        table = render_unicode_table(
            ["Metric", "Original", f"SL +{sl_delta:g}p"],
            [
                ["Stop Loss", str(orig.get("stop_loss")), str(cf.get("new_stop_loss"))],
                ["Outcome", str(orig.get("exit_reason")), str(cf.get("outcome"))],
                ["PnL", orig_pnl, est_pnl],
                ["Delta / Survived", "-", f"{pnl_diff} ({'YES' if cf.get('survived_sl') else 'NO'})"],
            ],
            align=["l", "r", "r"],
        )
        msg = (
            f"<b>● COUNTERFACTUAL REPLAY · TRADE #{trade_id} "
            f"({html.escape(str(res.get('symbol')))} {html.escape(str(res.get('direction')))})</b>\n"
            f"Entry: <code>{res.get('entry_price')}</code>\n"
            f"<pre>{html.escape(table)}</pre>\n"
            f"<i>Notes: {html.escape(str(res.get('notes') or ''))}</i>"
        )
        await update.message.reply_text(msg, parse_mode=ParseMode.HTML)
    except Exception as e:
        logger.error(f"Counterfactual command error: {e}", exc_info=True)
        await update.message.reply_text(f"Failed to run counterfactual simulation: {e}")


async def cmd_chronicle(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    if not bot._is_authorized(update):
        return await bot._reject_unauthorized(update)
    await update.message.chat.send_action(ChatAction.TYPING)
    args = ctx.args or []
    month = args[0] if args else None
    year = None
    if len(args) > 1:
        try:
            year = int(args[1])
        except ValueError:
            await update.message.reply_text(
                f"Invalid year format '{html.escape(args[1])}'. Example: <code>/chronicle Jan 2026</code>",
                parse_mode=ParseMode.HTML,
            )
            return
    from monika.application.analysis.tools.handlers.trade_intel import handle_get_market_chronicle

    res = await handle_get_market_chronicle({"month": month, "year": year or 2026, "limit": 10})
    chronicles = res.get("chronicles", [])
    if not chronicles:
        await update.message.reply_text(f"No chronicle entries found for {month or 'recent'} {year or ''}.")
        return
    lines = [f"<b>● MARKET CHRONICLE ({html.escape(str(month or 'Recent'))} {year or res.get('year')})</b>\n"]
    for c in chronicles[:8]:
        dt = html.escape(str(c.get("event_date", ""))[:10])
        cat = html.escape(str(c.get("category", "")).upper())
        hl = html.escape(str(c.get("headline", "")))
        lines.append(f"• <code>[{dt}]</code> <b>[{cat}]</b> {hl}")
        if c.get("narrative"):
            lines.append(f"  <i>{html.escape(str(c.get('narrative'))[:120])}...</i>\n")
    await update.message.reply_text("\n".join(lines), parse_mode=ParseMode.HTML)


async def cmd_export_chat(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message or not update.effective_user:
        return
    if not bot._is_authorized(update):
        return await bot._reject_unauthorized(update)
    await update.message.chat.send_action(ChatAction.TYPING)

    from monika.application.analysis.memory.sharegpt_exporter import ShareGptExporter
    from monika.application.services.telegram_command_service import TelegramCommandService

    _topic_session, db_session_key, _user_id, _chat_id, _is_adm = await resolve_telegram_chat_scope(bot, update)
    limit = 50
    if ctx.args:
        try:
            limit = int(ctx.args[0])
        except ValueError as exc:
            logger.debug("Ignoring invalid log limit argument %r: %s", ctx.args[0], exc)

    msgs = await TelegramCommandService.export_user_chat(db_session_key, limit)
    if not msgs:
        await update.message.reply_text("No conversation history available to export.")
        return

    sharegpt_data = ShareGptExporter.to_sharegpt_format(msgs)
    json_bytes = json.dumps(sharegpt_data, indent=2, ensure_ascii=False).encode("utf-8")
    doc = io.BytesIO(json_bytes)
    doc.name = f"chat_export_{db_session_key.replace(':', '_')}.json"
    await update.message.reply_document(
        document=doc,
        caption=f"<b>ShareGPT Trajectory Export</b> ({len(sharegpt_data)} turns)",
        parse_mode=ParseMode.HTML,
    )


async def cmd_undo(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message or not update.effective_user:
        return
    if not bot._is_authorized(update):
        return await bot._reject_unauthorized(update)
    await update.message.chat.send_action(ChatAction.TYPING)

    from monika.application.services.telegram_command_service import TelegramCommandService

    _topic_session, db_session_key, _user_id, _chat_id, _is_adm = await resolve_telegram_chat_scope(bot, update)
    deleted_turns = await TelegramCommandService.undo_user_chat(db_session_key)
    if deleted_turns <= 0:
        await update.message.reply_text("No previous messages available to undo.")
        return

    await update.message.reply_text(
        "<b>● CONVERSATION TURN UNDONE</b>\n"
        f"• Removed the last {deleted_turns} turn(s) from conversation context.\n"
        "• <i>Note: Executed MT5 broker transactions remain permanently recorded in the ledger.</i>",
        parse_mode=ParseMode.HTML,
    )


async def cmd_reset(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message or not update.effective_user:
        return
    if not bot._is_authorized(update):
        return await bot._reject_unauthorized(update)
    await update.message.chat.send_action(ChatAction.TYPING)

    topic_session, db_session_key, user_id, _chat_id, is_admin_user = await resolve_telegram_chat_scope(bot, update)
    is_topic = topic_session is not None or db_session_key.startswith("tg_topic_")
    agents = getattr(bot, "_chat_agents", None)
    deleted_count = 0
    matched_keys: list[Any] = []
    if isinstance(agents, dict):
        if is_topic:
            matched_keys = [
                k
                for k in list(agents.keys())
                if k == db_session_key or (isinstance(k, str) and k.startswith(f"{db_session_key}:"))
            ]
        else:
            matched_keys = [k for k in list(agents.keys()) if k in (db_session_key, user_id, str(user_id))]

    if matched_keys and isinstance(agents, dict):
        for key in matched_keys:
            agent = agents[key]
            res_count = await agent.reset(db_session_key)
            deleted_count = max(deleted_count, int(res_count or 0))
            del agents[key]
    else:
        from monika.interfaces.telegram.chat_agent import ChatAgent

        temp_agent = ChatAgent(bot.settings, db_session_key, is_admin=is_admin_user)
        deleted_count = await temp_agent.reset(db_session_key)

    await update.message.reply_text(
        "<b>● CONVERSATION SESSION RESET</b>\n"
        f"• Cleared <b>{deleted_count}</b> chat message(s) from session memory.\n"
        "• All pending proposals and session state have been restored to defaults.\n"
        "• You may begin a new conversation or analysis.",
        parse_mode=ParseMode.HTML,
    )


@authorized_admin_only
async def cmd_backup(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    await update.message.chat.send_action(ChatAction.TYPING)
    from monika.application.services.telegram_command_service import TelegramCommandService

    res = await TelegramCommandService.create_db_backup(bot.settings)
    if res.get("success"):
        text = (
            "<b>● DATABASE BACKUP COMPLETE</b>\n"
            f"• File: <code>{html.escape(str(res.get('backup_file')))}</code>\n"
            f"• Size: <code>{res.get('size_mb')} MB</code>\n"
            f"• Timestamp: <code>{html.escape(str(res.get('timestamp')))}</code>"
        )
    else:
        text = (
            f"<b>● DATABASE BACKUP FAILED</b>\n<code>{html.escape(str(res.get('error') or res.get('reason')))}</code>"
        )
    await update.message.reply_text(text, parse_mode=ParseMode.HTML)


async def cmd_playbooks(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    if not bot._is_authorized(update):
        return await bot._reject_unauthorized(update)
    await update.message.chat.send_action(ChatAction.TYPING)
    text = await bot._build_playbooks_text()
    await update.message.reply_text(sanitize_telegram_html(text), parse_mode=ParseMode.HTML)


@authorized_admin_only
async def cmd_rollback(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    await update.message.chat.send_action(ChatAction.TYPING)
    if not ctx.args:
        await update.message.reply_text(
            "Usage: <code>/rollback &lt;playbook_name&gt;</code>\nExample: <code>/rollback eurusd_trend</code>",
            parse_mode=ParseMode.HTML,
        )
        return
    name = ctx.args[0].strip()
    text = await bot._build_rollback_text(name)
    await update.message.reply_text(sanitize_telegram_html(text), parse_mode=ParseMode.HTML)


async def cmd_crystallized(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    if not bot._is_authorized(update):
        return await bot._reject_unauthorized(update)
    await update.message.chat.send_action(ChatAction.TYPING)
    text = await bot._build_crystallized_text()
    await update.message.reply_text(sanitize_telegram_html(text), parse_mode=ParseMode.HTML)


@authorized_admin_only
async def cmd_cron(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    await update.message.chat.send_action(ChatAction.TYPING)
    try:
        from monika.application.analysis.tools.domain.cron_tool import CronActionInput, handle_manage_cron
        from monika.application.scheduler.unified_cron_engine import get_unified_cron_engine

        args = ctx.args or []
        subcmd = args[0].lower() if args else "list"

        if subcmd == "list":
            list_res = await handle_manage_cron(
                CronActionInput(action="list", name=None, cron_expression=None, instruction=None, description=None)
            )
            jobs_data = list(list_res.get("jobs") or [])
            seen_names = {str(j.get("name") or "") for j in jobs_data}
            try:
                for ej in get_unified_cron_engine().list_jobs():
                    job_name = str(getattr(ej, "name", None) or getattr(ej, "job_id", ""))
                    if job_name and job_name not in seen_names:
                        jobs_data.append(
                            {
                                "name": job_name,
                                "cron_expression": getattr(ej, "schedule_expression", ""),
                                "instruction": getattr(ej, "prompt", ""),
                                "description": getattr(ej, "description", "UnifiedCronEngine job"),
                                "enabled": getattr(ej, "enabled", True),
                            }
                        )
                        seen_names.add(job_name)
            except Exception as exc:
                logger.debug("Scheduler job registry introspection skipped: %s", exc)
            if not jobs_data:
                await update.message.reply_text(
                    "<b>● UNIVERSAL CRON SCHEDULES</b>\n\nNo active cron schedules.",
                    parse_mode=ParseMode.HTML,
                )
                return
            lines = [f"<b>● UNIVERSAL CRON SCHEDULES ({len(jobs_data)} Active)</b>\n"]
            for j in jobs_data:
                status = "●" if j.get("enabled", True) else "○"
                desc = html.escape(str(j.get("description") or "Cron schedule"))
                instr = html.escape(str(j.get("instruction") or ""))
                lines.append(
                    f"{status} <b>{html.escape(str(j.get('name', '')))}</b> "
                    f"(<code>{html.escape(str(j.get('cron_expression', '')))}</code>)\n"
                    f"  <i>{desc}</i>\n  Prompt: <code>{instr[:60]}...</code>\n"
                )
            lines.append(
                "Use <code>/cron add &lt;name&gt; &lt;expr&gt; &lt;prompt&gt;</code> or <code>/cron remove &lt;name&gt;</code>."
            )
            await update.message.reply_text("\n".join(lines), parse_mode=ParseMode.HTML)
        elif subcmd == "remove" and len(args) > 1:
            name = args[1].strip()
            res = await handle_manage_cron(
                CronActionInput(action="remove", name=name, cron_expression=None, instruction=None, description=None)
            )
            if res.get("success"):
                await update.message.reply_text(
                    f"Cron schedule <code>{html.escape(name)}</code> has been removed.", parse_mode=ParseMode.HTML
                )
            else:
                await update.message.reply_text(
                    f"Cron schedule <code>{html.escape(name)}</code> was not found.", parse_mode=ParseMode.HTML
                )
        elif subcmd == "add" and len(args) >= 4:
            name, expr, prompt = parse_cron_add_args(args)
            if not prompt:
                await update.message.reply_text("Cron instruction prompt cannot be empty.", parse_mode=ParseMode.HTML)
                return
            res = await handle_manage_cron(
                CronActionInput(
                    action="add",
                    name=name,
                    cron_expression=expr,
                    instruction=prompt,
                    description=f"Telegram: {prompt[:40]}",
                )
            )
            if res.get("success"):
                await update.message.reply_text(
                    f"Cron schedule <code>{html.escape(name)}</code> (<code>{html.escape(expr)}</code>) registered.",
                    parse_mode=ParseMode.HTML,
                )
            else:
                await update.message.reply_text(
                    f"Failed to register cron schedule: {res.get('error') or 'Unknown error'}"
                )
        else:
            await update.message.reply_text(
                "<b>● CRON COMMAND USAGE</b>\n\n"
                "• <code>/cron</code> or <code>/cron list</code> — List all schedules\n"
                "• <code>/cron add &lt;name&gt; &lt;cron_expr&gt; &lt;prompt&gt;</code> — Add a new schedule\n"
                "  <i>Example:</i> <code>/cron add cot_scan */30 * * * * Run COT audit</code>\n"
                "• <code>/cron remove &lt;name&gt;</code> — Remove an existing schedule",
                parse_mode=ParseMode.HTML,
            )
    except Exception as exc:
        await update.message.reply_text(f"Error evaluating cron command: {exc}")
