"""
Operator Administration, Counterfactual, Chat Export, Backup, Playbooks, and Cron Handlers.
"""

from __future__ import annotations

import io
import json
import logging
from typing import Any, List, Tuple

from telegram import Update
from telegram.constants import ChatAction, ParseMode
from telegram.ext import ContextTypes

from monika.interfaces.telegram.controllers.common import authorized_admin_only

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
            "Usage: `/counterfactual <trade_id> [sl_pips_delta] [tp_pips_delta]`\nContoh: `/counterfactual 123 10.0` (simulasi jika SL 10 pips lebih lebar)",
            parse_mode=ParseMode.MARKDOWN,
        )
        return
    try:
        trade_id = int(args[0])
        sl_delta = float(args[1]) if len(args) > 1 else 10.0
        tp_delta = float(args[2]) if len(args) > 2 else 0.0
        from monika.application.services.telegram_command_service import TelegramCommandService

        res = await TelegramCommandService.simulate_counterfactual(trade_id, sl_delta, tp_delta)
        if res.get("status") == "error":
            await update.message.reply_text(f"[GAGAL] {res.get('message')}")
            return
        orig = res.get("original", {})
        cf = res.get("counterfactual", {})
        cf_pnl_diff = cf.get("pnl_diff")
        pnl_icon = "[AKTIF]" if (cf_pnl_diff is not None and cf_pnl_diff >= 0) else "[KRITIS]"
        orig_pnl = f"${orig['pnl']:.2f}" if orig.get("pnl") is not None else "N/A"
        est_pnl = f"${cf['estimated_pnl']:.2f}" if cf.get("estimated_pnl") is not None else "N/A"
        pnl_diff = f"{pnl_icon} `${cf_pnl_diff:+.2f}`" if cf_pnl_diff is not None else "N/A"
        msg = (
            f"[RISET] *Counterfactual Replay: Trade #{trade_id} ({res.get('symbol')} {res.get('direction')})*\n"
            f"Entry: `{res.get('entry_price')}`\n\n"
            f"[LAPORAN] *Hasil Asli:*\n"
            f"• SL: `{orig.get('stop_loss')}` | TP: `{orig.get('take_profit')}`\n"
            f"• Exit Reason: `{orig.get('exit_reason')}`\n"
            f"• Realized PnL: `{orig_pnl}`\n\n"
            f"[UJI COBA] *Skenario Counterfactual (SL +{sl_delta} pips):*\n"
            f"• New SL: `{cf.get('new_stop_loss')}`\n"
            f"• Survived SL: `{'YA' if cf.get('survived_sl') else 'TIDAK'}`\n"
            f"• Outcome: `{cf.get('outcome')}`\n"
            f"• Est. PnL: `{est_pnl}`\n"
            f"• PnL Delta: {pnl_diff}\n\n"
            f"[CATATAN] *Catatan:* {res.get('notes')}"
        )
        await update.message.reply_text(msg, parse_mode=ParseMode.MARKDOWN)
    except Exception as e:
        logger.error(f"Counterfactual command error: {e}", exc_info=True)
        await update.message.reply_text(f"[ERROR] Gagal menjalankan counterfactual: {e}")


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
                f"[ERROR] Format tahun '{args[1]}' tidak valid. Gunakan angka tahun, contoh: `/chronicle Jan 2026`",
                parse_mode=ParseMode.MARKDOWN,
            )
            return
    from monika.application.analysis.tools.handlers.trade_intel import handle_get_market_chronicle

    res = await handle_get_market_chronicle({"month": month, "year": year or 2026, "limit": 10})
    chronicles = res.get("chronicles", [])
    if not chronicles:
        await update.message.reply_text(
            f"[LOG] Tidak ada catatan chronicle untuk periode {month or 'terkini'} {year or ''}."
        )
        return
    lines = [f"[LOG] *Market Chronicle ({month or 'Terkini'} {year or res.get('year')}):*\n"]
    for c in chronicles[:8]:
        dt = str(c.get("event_date", ""))[:10]
        cat = str(c.get("category", "")).upper()
        hl = c.get("headline", "")
        lines.append(f"• `[{dt}]` *[{cat}]* {hl}")
        if c.get("narrative"):
            lines.append(f"  _{c.get('narrative')[:120]}..._\n")
    await update.message.reply_text("\n".join(lines), parse_mode=ParseMode.MARKDOWN)


async def cmd_export_chat(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message or not update.effective_user:
        return
    if not bot._is_authorized(update):
        return await bot._reject_unauthorized(update)
    await update.message.chat.send_action(ChatAction.TYPING)

    from monika.application.analysis.memory.sharegpt_exporter import ShareGptExporter
    from monika.application.services.telegram_command_service import TelegramCommandService

    user_id = str(update.effective_user.id)
    limit = 50
    if ctx.args:
        try:
            limit = int(ctx.args[0])
        except ValueError:
            logging.getLogger("monika.suppressed").debug("suppressed")

    msgs = await TelegramCommandService.export_user_chat(user_id, limit)
    if not msgs:
        await update.message.reply_text("Tidak ada riwayat percakapan untuk diekspor.")
        return

    sharegpt_data = ShareGptExporter.to_sharegpt_format(msgs)
    json_bytes = json.dumps(sharegpt_data, indent=2, ensure_ascii=False).encode("utf-8")
    doc = io.BytesIO(json_bytes)
    doc.name = f"chat_export_{user_id}.json"
    await update.message.reply_document(
        document=doc,
        caption=f"[KIRIM] *ShareGPT Trajectory Export* ({len(sharegpt_data)} turns)",
        parse_mode=ParseMode.MARKDOWN,
    )


async def cmd_undo(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message or not update.effective_user:
        return
    if not bot._is_authorized(update):
        return await bot._reject_unauthorized(update)
    await update.message.chat.send_action(ChatAction.TYPING)

    from monika.application.services.telegram_command_service import TelegramCommandService

    user_id = str(update.effective_user.id)
    deleted_turns = await TelegramCommandService.undo_user_chat(user_id)
    if deleted_turns <= 0:
        await update.message.reply_text("Tidak ada pesan sebelumnya yang dapat di-undo.")
        return

    await update.message.reply_text(
        "↩ *Percakapan Berhasil Di-Undo*\n"
        f"• Pesan terakhir ({deleted_turns} giliran) dihapus dari memori konteks.\n"
        "• _Catatan: Transaksi broker MT5 tetap permanen di ledger._",
        parse_mode=ParseMode.MARKDOWN,
    )


async def cmd_reset(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message or not update.effective_user:
        return
    if not bot._is_authorized(update):
        return await bot._reject_unauthorized(update)
    await update.message.chat.send_action(ChatAction.TYPING)

    user_id = str(update.effective_user.id)
    chat_id = update.effective_chat.id if update.effective_chat else int(user_id)
    thread_id = getattr(update.message, "message_thread_id", None)

    if isinstance(thread_id, int) and hasattr(bot, "topic_manager") and bot.topic_manager:
        session_id = await bot.topic_manager.get_session_for_topic(chat_id, thread_id)
        agent_key = session_id or f"tg_topic_{chat_id}_{thread_id}"
    else:
        agent_key = user_id

    deleted_count = 0
    if hasattr(bot, "_chat_agents") and agent_key in bot._chat_agents:
        agent = bot._chat_agents[agent_key]
        deleted_count = await agent.reset(agent_key)
        del bot._chat_agents[agent_key]
    else:
        from monika.interfaces.telegram.chat_agent import ChatAgent

        temp_agent = ChatAgent(bot.settings, agent_key)
        deleted_count = await temp_agent.reset(agent_key)

    await update.message.reply_text(
        "♻️ <b>Sesi Percakapan Berhasil Direset</b>\n"
        f"• Sebanyak <b>{deleted_count}</b> pesan obrolan telah dibersihkan dari memori konteks.\n"
        "• Seluruh pending proposal dan model state telah dikembalikan ke awal.\n"
        "• Anda dapat memulai diskusi atau analisis baru.",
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
            f"[SIMPAN] *Database Backup Sukses!*\n"
            f"• File: `{res.get('backup_file')}`\n"
            f"• Ukuran: `{res.get('size_mb')} MB`\n"
            f"• Waktu: `{res.get('timestamp')}`"
        )
    else:
        text = f"[GAGAL] *Database Backup Gagal:*\n`{res.get('error') or res.get('reason')}`"
    await update.message.reply_text(text, parse_mode=ParseMode.MARKDOWN)


async def cmd_playbooks(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    if not bot._is_authorized(update):
        return await bot._reject_unauthorized(update)
    await update.message.chat.send_action(ChatAction.TYPING)
    text = await bot._build_playbooks_text()
    await update.message.reply_text(text, parse_mode=ParseMode.MARKDOWN)


@authorized_admin_only
async def cmd_rollback(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    await update.message.chat.send_action(ChatAction.TYPING)
    if not ctx.args:
        await update.message.reply_text(
            "Format: `/rollback <playbook_name>`\nContoh: `/rollback eurusd_trend`", parse_mode=ParseMode.MARKDOWN
        )
        return
    name = ctx.args[0].strip()
    text = await bot._build_rollback_text(name)
    await update.message.reply_text(text, parse_mode=ParseMode.MARKDOWN)


async def cmd_crystallized(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    if not bot._is_authorized(update):
        return await bot._reject_unauthorized(update)
    await update.message.chat.send_action(ChatAction.TYPING)
    text = await bot._build_crystallized_text()
    await update.message.reply_text(text, parse_mode=ParseMode.MARKDOWN)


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
            except Exception:
                logging.getLogger("monika.suppressed").debug("suppressed")
            if not jobs_data:
                await update.message.reply_text(
                    "[WAKTU] *Universal Cron Schedules*\n\nTidak ada jadwal cron aktif.",
                    parse_mode=ParseMode.MARKDOWN,
                )
                return
            lines = [f"[WAKTU] *Universal Cron Schedules ({len(jobs_data)} Active)*\n"]
            for j in jobs_data:
                status = "[BERHASIL]" if j.get("enabled", True) else "[DIJEDA]"
                desc = j.get("description") or "Cron schedule"
                instr = str(j.get("instruction") or "")
                lines.append(
                    f"{status} *{j.get('name', '')}* (`{j.get('cron_expression', '')}`)\n"
                    f"  _{desc}_\n  Prompt: `{instr[:60]}...`\n"
                )
            lines.append("Gunakan `/cron add <name> <expr> <prompt>` atau `/cron remove <name>`.")
            await update.message.reply_text("\n".join(lines), parse_mode=ParseMode.MARKDOWN)
        elif subcmd == "remove" and len(args) > 1:
            name = args[1].strip()
            res = await handle_manage_cron(
                CronActionInput(action="remove", name=name, cron_expression=None, instruction=None, description=None)
            )
            if res.get("success"):
                await update.message.reply_text(
                    f"[BERHASIL] Jadwal cron `{name}` berhasil dihapus.", parse_mode=ParseMode.MARKDOWN
                )
            else:
                await update.message.reply_text(
                    f"[GAGAL] Jadwal cron `{name}` tidak ditemukan.", parse_mode=ParseMode.MARKDOWN
                )
        elif subcmd == "add" and len(args) >= 4:
            name, expr, prompt = parse_cron_add_args(args)
            if not prompt:
                await update.message.reply_text(
                    "[GAGAL] Prompt instruksi cron tidak boleh kosong.", parse_mode=ParseMode.MARKDOWN
                )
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
                    f"[BERHASIL] Jadwal cron `{name}` (`{expr}`) berhasil didaftarkan.",
                    parse_mode=ParseMode.MARKDOWN,
                )
            else:
                await update.message.reply_text(f"[GAGAL] {res.get('error') or 'Gagal mendaftarkan jadwal cron.'}")
        else:
            await update.message.reply_text(
                "[WAKTU] *Penggunaan Perintah Cron*\n\n"
                "• `/cron` atau `/cron list` : Tampilkan seluruh jadwal\n"
                "• `/cron add <nama> <cron_expr> <prompt>` : Tambah jadwal baru\n"
                "  _Contoh:_ `/cron add cot_scan */30 * * * * Jalankan audit COT`\n"
                "• `/cron remove <nama>` : Hapus jadwal yang ada",
                parse_mode=ParseMode.MARKDOWN,
            )
    except Exception as exc:
        await update.message.reply_text(f"[GAGAL] Error mengevaluasi perintah cron: {exc}")
