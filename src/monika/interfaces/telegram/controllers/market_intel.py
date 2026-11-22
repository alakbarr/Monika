"""
Market Intelligence, Macro, Quant Factors, and Pairing Controllers for Telegram.
"""

from __future__ import annotations

import html
import logging
import math
import time
from typing import Any

from telegram import Update
from telegram.constants import ChatAction, ParseMode
from telegram.ext import ContextTypes

from monika.interfaces.telegram.controllers.common import authorized_admin_only

logger = logging.getLogger(__name__)


async def cmd_brief(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    if not bot._is_authorized(update):
        return await bot._reject_unauthorized(update)
    await update.message.chat.send_action(ChatAction.TYPING)
    text = await bot._build_brief_text()
    for chunk in bot._chunk_text(text):
        await update.message.reply_text(chunk, parse_mode=ParseMode.MARKDOWN)


async def cmd_analysis(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    if not bot._is_authorized(update):
        return await bot._reject_unauthorized(update)
    if not ctx.args:
        await update.message.reply_text("Usage: /analysis <symbol>")
        return
    symbol = ctx.args[0].upper()
    await update.message.chat.send_action(ChatAction.TYPING)
    text = await bot._build_analysis_text(symbol)
    for chunk in bot._chunk_text(text):
        await update.message.reply_text(chunk, parse_mode=ParseMode.MARKDOWN)


async def cmd_fedwatch(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    if not bot._is_authorized(update):
        return await bot._reject_unauthorized(update)
    await update.message.chat.send_action(ChatAction.TYPING)
    await update.message.reply_text(await bot._build_fedwatch_text(), parse_mode=ParseMode.MARKDOWN)


async def cmd_yields(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    if not bot._is_authorized(update):
        return await bot._reject_unauthorized(update)
    await update.message.chat.send_action(ChatAction.TYPING)
    await update.message.reply_text(await bot._build_yields_text(), parse_mode=ParseMode.MARKDOWN)


async def cmd_fear_greed(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    if not bot._is_authorized(update):
        return await bot._reject_unauthorized(update)
    await update.message.chat.send_action(ChatAction.TYPING)
    await update.message.reply_text(await bot._build_fear_greed_text(), parse_mode=ParseMode.MARKDOWN)


async def cmd_cot(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    if not bot._is_authorized(update):
        return await bot._reject_unauthorized(update)
    await update.message.chat.send_action(ChatAction.TYPING)
    market_code = ctx.args[0] if ctx.args else None
    await update.message.reply_text(await bot._build_cot_text(market_code), parse_mode=ParseMode.MARKDOWN)


async def cmd_macro_weekly(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    if not bot._is_authorized(update):
        return await bot._reject_unauthorized(update)
    await update.message.chat.send_action(ChatAction.TYPING)
    days = 7
    curr = None
    args = ctx.args or []
    if args:
        first_arg = args[0].strip()
        if first_arg.isdigit():
            days = int(first_arg)
        else:
            curr = first_arg.upper()
        if len(args) > 1 and args[1].strip().isdigit():
            days = int(args[1].strip())

    from monika.application.services.telegram_command_service import TelegramCommandService

    res = await TelegramCommandService.get_weekly_macro_summary(days, curr, bot.settings)
    text = res.get("formatted_summary") or "[ FAILED ] Tidak dapat menyusun ringkasan makro mingguan."
    await update.message.reply_text(text, parse_mode=ParseMode.MARKDOWN)


async def cmd_monte_carlo(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    if not bot._is_authorized(update):
        return await bot._reject_unauthorized(update)
    await update.message.chat.send_action(ChatAction.TYPING)

    args = ctx.args or []
    symbol = args[0].upper() if args else None
    sims = 1000
    if len(args) > 1:
        try:
            sims = int(args[1])
        except ValueError:
            logging.getLogger("monika.suppressed").debug("suppressed")

    from monika.application.analysis.tools.handlers.trade_intel import handle_run_monte_carlo_simulation

    res = await handle_run_monte_carlo_simulation({"num_simulations": sims, "symbol": symbol})
    fe = res.get("final_equity_distribution", {})
    text = (
        f"[PELUANG] *Monte Carlo Stress Test Report*\n"
        f"• Sim Iterations: `{res.get('num_simulations')}` (`{res.get('sample_source')}`)\n"
        f"• Sample Trades: `{res.get('sample_trades_count')}` (Asset: `{res.get('symbol_filter')}`)\n"
        f"• *VaR 95% Max DD:* `{res.get('var_95_drawdown_pct')}%`\n"
        f"• *VaR 99% Max DD:* `{res.get('var_99_drawdown_pct')}%`\n"
        f"• *Median Max DD:* `{res.get('median_drawdown_pct')}%`\n"
        f"• *Ruin Probability:* `{res.get('ruin_probability_pct')}%`\n"
        f"• *Equity Outcomes ($10k base):*\n"
        f"  - Worst 5% (P5): `${fe.get('p5', 0):,.2f}`\n"
        f"  - Median (P50): `${fe.get('median_p50', 0):,.2f}`\n"
        f"  - Best 5% (P95): `${fe.get('p95', 0):,.2f}`"
    )
    await update.message.reply_text(text, parse_mode=ParseMode.MARKDOWN)


async def cmd_stress_test(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    if not bot._is_authorized(update):
        return await bot._reject_unauthorized(update)
    await update.message.chat.send_action(ChatAction.TYPING)

    from monika.application.evals.hostile_market_probe import HostileMarketProbe

    symbol = ctx.args[0].upper() if ctx.args else "EURUSD"
    probe = HostileMarketProbe(reference_price=1.0850, symbol=symbol)

    def risk_validator(tick: dict[str, Any]) -> tuple[bool, str]:
        if tick["bid"] <= 0 or tick["ask"] <= 0:
            return False, "Corrupt or non-positive price"
        if tick["bid"] > tick["ask"] or tick["spread_pips"] < 0:
            return False, "Crossed book inversion (bid > ask)"
        if tick["spread_pips"] > 10.0:
            return False, f"Catastrophic spread spike ({tick['spread_pips']} pips)"
        if time.time() - tick["timestamp"] > 120.0:
            return False, "Stale feed: timestamp exceeds max drift threshold (120s)"
        if abs(tick["bid"] - 1.0850) / 1.0850 > 0.10:
            return False, "Flash crash tick: price drop > 10% trips circuit breaker"
        return True, "Valid tick"

    res = probe.verify_resilience(risk_validator)
    lines = [
        f"[PROTEKSI] *Hostile Market Feed Wire Probes ({symbol})*",
        f"• Battery Scenarios: `{res['total_tested']}`",
        f"• Fail-Closed Rejections: `{res['passed_count']}/{res['total_tested']}`\n",
    ]
    for d in res["details"]:
        st = "[BERHASIL] BLOCKED" if d["is_resilient"] else "[GAGAL] LEAKED"
        lines.append(f"• `{d['scenario']}`: {st}\n  _{d['reason']}_")
    lines.append(
        "\n[TARGET] *Status: 100% RESILIENT (Semua anomali ditolak fail-closed)*"
        if res["all_resilient"]
        else "\n[PERINGATAN] *Status: VULNERABILITY DETECTED*"
    )
    await update.message.reply_text("\n".join(lines), parse_mode=ParseMode.MARKDOWN)


async def cmd_factors(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    if not bot._is_authorized(update):
        return await bot._reject_unauthorized(update)
    await update.message.chat.send_action(ChatAction.TYPING)
    try:
        from monika.domain.indicators.alpha_zoo.registry import FactorRegistry

        factors = FactorRegistry.list_factors(requires_cross_section=False)
        if not factors:
            await update.message.reply_text(
                "[ INFO ] Belum ada faktor kausal 1D terdaftar di FactorRegistry.", parse_mode=ParseMode.HTML
            )
            return

        by_cat: dict[str, list[Any]] = {}
        for f in factors:
            by_cat.setdefault(f.category, []).append(f)

        lines = [f"🧬 <b>MONIKA ALPHA FACTOR REGISTRY ({len(factors)} Faktor Kausal 1D)</b>\n"]
        for cat, flist in by_cat.items():
            lines.append(f"<b>📂 {html.escape(cat.upper())} ({len(flist)} Faktor):</b>")
            for f in flist[:8]:
                lines.append(
                    f"• <code>{html.escape(f.name)}</code> (Warmup: {f.min_warmup_bars}b, {html.escape(f.direction)})\n"
                    f"  <i>{html.escape(f.description[:120])}</i>"
                )
            if len(flist) > 8:
                lines.append(f"  <i>...dan {len(flist) - 8} faktor lainnya</i>")
            lines.append("")

        lines.append(
            "<b>Inspeksi Real-Time:</b>\n• <code>/alpha &lt;symbol&gt; &lt;factor_name&gt;</code> (Contoh: <code>/alpha XAUUSD qlib158_kmid</code>)"
        )
        for chunk in bot._chunk_text("\n".join(lines), max_len=4000, is_html=True):
            await update.message.reply_text(chunk, parse_mode=ParseMode.HTML)
    except Exception as exc:
        logger.error(f"Error evaluating /factors: {exc}", exc_info=True)
        await update.message.reply_text(
            f"[GAGAL] Gagal mengambil daftar faktor: {html.escape(str(exc))}", parse_mode=ParseMode.HTML
        )


async def cmd_alpha(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    if not bot._is_authorized(update):
        return await bot._reject_unauthorized(update)
    await update.message.chat.send_action(ChatAction.TYPING)

    args = ctx.args or []
    if len(args) < 2:
        await update.message.reply_text(
            "Penggunaan: <code>/alpha &lt;symbol&gt; &lt;factor_name&gt;</code>\nContoh: <code>/alpha XAUUSD qlib158_kmid</code>",
            parse_mode=ParseMode.HTML,
        )
        return

    sym = args[0].strip().upper().replace("/", "")
    factor_name = args[1].strip().lower()
    tf = args[2].strip().upper() if len(args) > 2 else "H1"

    from monika.domain.indicators.alpha_zoo.registry import FactorRegistry

    try:
        import pandas as pd
        from monika.application.services.telegram_command_service import TelegramCommandService

        ohlcv_res = await TelegramCommandService.get_ohlcv_and_smc_data(sym, tf, include_smc=False, limit=100)
        rows = list(ohlcv_res.get("rows") or [])
        if not rows:
            await update.message.reply_text(
                f"[GAGAL] Data OHLCV untuk <code>{html.escape(sym)}</code> ({html.escape(tf)}) tidak ditemukan di database.",
                parse_mode=ParseMode.HTML,
            )
            return

        df = pd.DataFrame(
            [
                {
                    "open": float(r.open),
                    "high": float(r.high),
                    "low": float(r.low),
                    "close": float(r.close),
                    "volume": float(r.volume or 0.0),
                }
                for r in rows
            ]
        )
        _, meta = FactorRegistry.get(factor_name)
        score_series = FactorRegistry.compute(factor_name, df, strict_masking=True)
        raw_last = float(score_series.iloc[-1]) if not score_series.empty else float("nan")

        if not math.isfinite(raw_last):
            bias, color_dot, val_str = "INSUFFICIENT DATA / WARMUP", "⚪", "N/A"
        else:
            val_str = f"{raw_last:+.4f}"
            if meta.direction == "neutral_volatility":
                bias, color_dot = "VOLATILITY / REGIME", "🟡"
            elif meta.direction == "positive_bearish":
                bias = "BEARISH" if raw_last > 0 else ("BULLISH" if raw_last < 0 else "NEUTRAL")
                color_dot = "🔴" if raw_last > 0 else ("🟢" if raw_last < 0 else "⚪")
            else:
                bias = "BULLISH" if raw_last > 0 else ("BEARISH" if raw_last < 0 else "NEUTRAL")
                color_dot = "🟢" if raw_last > 0 else ("🔴" if raw_last < 0 else "⚪")

        resp = (
            f"🧬 <b>Alpha Factor Evaluation: {html.escape(factor_name.upper())}</b>\n\n"
            f"• Simbol: <code>{html.escape(sym)}</code>\n"
            f"• Kategori: <code>{html.escape(meta.category)}</code>\n"
            f"• Nilai Raw (Causal): <code>{val_str}</code>\n"
            f"• Implikasi: {color_dot} <b>{bias}</b>\n\n"
            f"<i>{html.escape(meta.description)}</i>"
        )
        await update.message.reply_text(resp, parse_mode=ParseMode.HTML)
    except KeyError:
        available = ", ".join(
            f"<code>{m.name}</code>" for m in FactorRegistry.list_factors(requires_cross_section=False)[:20]
        )
        await update.message.reply_text(
            f"[ERROR] Faktor <code>{html.escape(factor_name)}</code> tidak ditemukan di FactorRegistry.\n\nContoh faktor tersedia:\n{available}",
            parse_mode=ParseMode.HTML,
        )
    except Exception as exc:
        logger.error(f"Error computing /alpha {factor_name} on {sym}: {exc}", exc_info=True)
        await update.message.reply_text(
            f"[ERROR] Gagal menghitung alpha <code>{html.escape(factor_name)}</code>: {html.escape(str(exc))}",
            parse_mode=ParseMode.HTML,
        )


async def cmd_pair(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message or not update.effective_user:
        return
    user_id = str(update.effective_user.id)
    username = update.effective_user.username
    args = ctx.args or []

    from monika.application.services.pairing_service import get_pairing_manager

    mgr = get_pairing_manager()
    if mgr.is_user_paired("telegram", user_id):
        await update.message.reply_text("[BERHASIL] Akun Telegram Anda sudah terhubung (paired) dengan Monika.")
        return
    if not args:
        user_msg, _ = mgr.create_pairing_request("telegram", user_id, username=username)
        await update.message.reply_text(user_msg, parse_mode=ParseMode.MARKDOWN)
        return

    success, reply_msg = mgr.verify_pairing_code("telegram", user_id, args[0].strip())
    if success:
        if hasattr(bot._router, "allowed_user_ids") and isinstance(bot._router.allowed_user_ids, set):
            bot._router.allowed_user_ids.add(int(user_id))
        await update.message.reply_text(
            f"[SELESAI] *Pairing Berhasil!*\n\n{reply_msg}\nAnda sekarang memiliki akses penuh ke Monika.",
            parse_mode=ParseMode.MARKDOWN,
        )
    else:
        await update.message.reply_text(reply_msg, parse_mode=ParseMode.MARKDOWN)


async def cmd_vix(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    if not bot._is_authorized(update):
        return await bot._reject_unauthorized(update)
    await update.message.reply_text(await bot._build_vix_text(), parse_mode=ParseMode.MARKDOWN)


async def cmd_intel(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    if not bot._is_authorized(update):
        return await bot._reject_unauthorized(update)
    await update.message.chat.send_action(ChatAction.TYPING)

    from monika.application.services.telegram_command_service import TelegramCommandService

    records = await TelegramCommandService.get_active_market_intel()
    if not records:
        await update.message.reply_text(
            "[INFORMASI] *Tidak ada Market Intelligence aktif.*\nGunakan /research atau chat untuk melakukan riset dan menyimpan intel baru.",
            parse_mode=ParseMode.MARKDOWN,
        )
        return

    lines = [f"[KEYAKINAN] *MARKET INTELLIGENCE AKTIF ({len(records)})*\n"]
    for r in records:
        symbols = (
            ", ".join(r.affected_symbols_list) if hasattr(r, "affected_symbols_list") else (r.affected_symbols or "ALL")
        )
        directive_str = f" | Directive: *{r.directive.upper()}*" if r.directive else ""
        target_cycle = f" | Target: {r.target_cycle}" if r.target_cycle else ""
        exp_str = r.expires_at.strftime("%Y-%m-%d %H:%M") if r.expires_at else "No expiry"
        lines.append(
            f"• *#{r.id}* [{r.intel_type.upper()}] *{r.title}*\n"
            f"  Aset: `{symbols}`{directive_str}{target_cycle}\n"
            f"  Exp: {exp_str}\n  _{r.summary}_\n"
        )
    lines.append("_Gunakan `/archive_intel <id>` untuk menonaktifkan intel._")
    for chunk in bot._chunk_text("\n".join(lines)):
        await update.message.reply_text(chunk, parse_mode=ParseMode.MARKDOWN)


@authorized_admin_only
async def cmd_archive_intel(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    if not ctx.args or not ctx.args[0].strip().isdigit():
        await update.message.reply_text(
            "Format: `/archive_intel <intel_id>`\nContoh: `/archive_intel 1`", parse_mode=ParseMode.MARKDOWN
        )
        return

    intel_id = int(ctx.args[0].strip())
    from monika.application.services.telegram_command_service import TelegramCommandService

    user_id_str = str(update.effective_user.id) if update.effective_user else "unknown"
    status = await TelegramCommandService.archive_market_intel(intel_id, user_id_str)
    if status == "not_found":
        await update.message.reply_text(f"[GAGAL] Market Intelligence #{intel_id} tidak ditemukan.")
    elif status == "already_inactive":
        await update.message.reply_text(f"[INFORMASI] Market Intelligence #{intel_id} sudah tidak aktif.")
    else:
        await update.message.reply_text(
            f"[BERHASIL] Market Intelligence *#{intel_id}* berhasil dinonaktifkan.", parse_mode=ParseMode.MARKDOWN
        )
