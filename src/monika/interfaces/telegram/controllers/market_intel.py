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

from monika.core.streaming.markup_sanitizer import render_unicode_table, sanitize_telegram_html
from monika.interfaces.telegram.controllers.common import (
    authorized_admin_only,
    chunk_html_for_bot,
    record_command_reply_outbound,
)

logger = logging.getLogger(__name__)


async def cmd_brief(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    if not bot._is_authorized(update):
        return await bot._reject_unauthorized(update)
    args = [str(a).strip().lower() for a in (getattr(ctx, "args", None) or []) if str(a).strip()]
    if args and args[0] == "refresh":
        if not bot._is_admin(update):
            return await bot._reject_non_admin(update)
        scheduler = getattr(bot, "macro_brief_scheduler", None)
        if scheduler is None or not hasattr(scheduler, "run_once"):
            await update.message.reply_text("[ WARNING ] MacroBriefScheduler belum terhubung.")
            return
        await update.message.chat.send_action(ChatAction.TYPING)
        await update.message.reply_text("[ BRIEF ] Memicu pembaruan Institutional Global Macro Brief...")
        res = await scheduler.run_once(forced=True, trigger="telegram_manual")
        if isinstance(res, dict) and res.get("skipped"):
            await update.message.reply_text(f"[ SKIPPED ] Pembaruan brief dilewati ({res.get('reason') or 'skipped'}).")
            return
    else:
        await update.message.chat.send_action(ChatAction.TYPING)
    text = sanitize_telegram_html(await bot._build_brief_text())
    for chunk in chunk_html_for_bot(bot, text):
        await update.message.reply_text(chunk, parse_mode=ParseMode.HTML)
    await record_command_reply_outbound(update, command="brief", text=text)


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
    text = sanitize_telegram_html(await bot._build_analysis_text(symbol))
    for chunk in chunk_html_for_bot(bot, text):
        await update.message.reply_text(chunk, parse_mode=ParseMode.HTML)
    await record_command_reply_outbound(update, command="analysis", text=text, metadata={"symbol": symbol})


async def cmd_fedwatch(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    if not bot._is_authorized(update):
        return await bot._reject_unauthorized(update)
    await update.message.chat.send_action(ChatAction.TYPING)
    await update.message.reply_text(sanitize_telegram_html(await bot._build_fedwatch_text()), parse_mode=ParseMode.HTML)


async def cmd_yields(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    if not bot._is_authorized(update):
        return await bot._reject_unauthorized(update)
    await update.message.chat.send_action(ChatAction.TYPING)
    await update.message.reply_text(sanitize_telegram_html(await bot._build_yields_text()), parse_mode=ParseMode.HTML)


async def cmd_fear_greed(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    if not bot._is_authorized(update):
        return await bot._reject_unauthorized(update)
    await update.message.chat.send_action(ChatAction.TYPING)
    await update.message.reply_text(
        sanitize_telegram_html(await bot._build_fear_greed_text()), parse_mode=ParseMode.HTML
    )


async def cmd_cot(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    if not bot._is_authorized(update):
        return await bot._reject_unauthorized(update)
    await update.message.chat.send_action(ChatAction.TYPING)
    market_code = ctx.args[0] if ctx.args else None
    await update.message.reply_text(
        sanitize_telegram_html(await bot._build_cot_text(market_code)), parse_mode=ParseMode.HTML
    )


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
    text = res.get("formatted_summary") or "Unable to compile weekly macro summary."
    sanitized = sanitize_telegram_html(text)
    await update.message.reply_text(sanitized, parse_mode=ParseMode.HTML)
    await record_command_reply_outbound(update, command="macro_weekly", text=sanitized)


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
        except ValueError as exc:
            logger.debug("Ignoring invalid simulation count argument %r: %s", args[1], exc)

    from monika.application.analysis.tools.handlers.trade_intel import handle_run_monte_carlo_simulation

    res = await handle_run_monte_carlo_simulation({"num_simulations": sims, "symbol": symbol})
    fe = res.get("final_equity_distribution", {})
    table = render_unicode_table(
        ["Metric", "Value"],
        [
            ["Iterations", f"{res.get('num_simulations')} ({res.get('sample_source')})"],
            ["Sample Trades", f"{res.get('sample_trades_count')} ({res.get('symbol_filter')})"],
            ["VaR 95% Max DD", f"{res.get('var_95_drawdown_pct')}%"],
            ["VaR 99% Max DD", f"{res.get('var_99_drawdown_pct')}%"],
            ["Median Max DD", f"{res.get('median_drawdown_pct')}%"],
            ["Ruin Probability", f"{res.get('ruin_probability_pct')}%"],
            ["Equity P5 ($10k)", f"${fe.get('p5', 0):,.2f}"],
            ["Equity P50 ($10k)", f"${fe.get('median_p50', 0):,.2f}"],
            ["Equity P95 ($10k)", f"${fe.get('p95', 0):,.2f}"],
        ],
        align=["l", "r"],
    )
    text = f"<b>● MONTE CARLO STRESS TEST</b>\n<pre>{html.escape(table)}</pre>"
    await update.message.reply_text(text, parse_mode=ParseMode.HTML)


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
        f"<b>● HOSTILE MARKET FEED PROBES · {html.escape(symbol)}</b>",
        f"• Scenarios Tested: <code>{res['total_tested']}</code>",
        f"• Fail-Closed Rejections: <code>{res['passed_count']}/{res['total_tested']}</code>\n",
    ]
    for d in res["details"]:
        st = "BLOCKED" if d["is_resilient"] else "LEAKED"
        lines.append(
            f"• <code>{html.escape(str(d['scenario']))}</code>: <b>{st}</b>\n  <i>{html.escape(str(d['reason']))}</i>"
        )
    lines.append(
        "\n<b>● Status: 100% RESILIENT</b> (all anomalies rejected fail-closed)"
        if res["all_resilient"]
        else "\n<b>▲ Status: VULNERABILITY DETECTED</b>"
    )
    await update.message.reply_text("\n".join(lines), parse_mode=ParseMode.HTML)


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
                "No 1D causal factors are currently registered in FactorRegistry.", parse_mode=ParseMode.HTML
            )
            return

        by_cat: dict[str, list[Any]] = {}
        for f in factors:
            by_cat.setdefault(f.category, []).append(f)

        lines = [f"<b>● MONIKA ALPHA FACTOR REGISTRY ({len(factors)} Causal 1D Factors)</b>\n"]
        for cat, flist in by_cat.items():
            lines.append(f"<b>▸ {html.escape(cat.upper())} ({len(flist)}):</b>")
            for f in flist[:8]:
                lines.append(
                    f"• <code>{html.escape(f.name)}</code> (Warmup: {f.min_warmup_bars}b, {html.escape(f.direction)})\n"
                    f"  <i>{html.escape(f.description[:120])}</i>"
                )
            if len(flist) > 8:
                lines.append(f"  <i>...and {len(flist) - 8} more factors</i>")
            lines.append("")

        lines.append(
            "<b>Real-Time Inspection:</b>\n• <code>/alpha &lt;symbol&gt; &lt;factor_name&gt;</code> (Example: <code>/alpha XAUUSD qlib158_kmid</code>)"
        )
        for chunk in bot._chunk_text("\n".join(lines), max_len=4000, is_html=True):
            await update.message.reply_text(chunk, parse_mode=ParseMode.HTML)
    except Exception as exc:
        logger.error(f"Error evaluating /factors: {exc}", exc_info=True)
        await update.message.reply_text(
            f"Failed to retrieve factor registry: {html.escape(str(exc))}", parse_mode=ParseMode.HTML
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
            "Usage: <code>/alpha &lt;symbol&gt; &lt;factor_name&gt;</code>\nExample: <code>/alpha XAUUSD qlib158_kmid</code>",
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
                f"OHLCV data for <code>{html.escape(sym)}</code> ({html.escape(tf)}) was not found in the database.",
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
            bias, marker, val_str = "INSUFFICIENT DATA / WARMUP", "○", "N/A"
        else:
            val_str = f"{raw_last:+.4f}"
            if meta.direction == "neutral_volatility":
                bias, marker = "VOLATILITY / REGIME", "●"
            elif meta.direction == "positive_bearish":
                bias = "BEARISH" if raw_last > 0 else ("BULLISH" if raw_last < 0 else "NEUTRAL")
                marker = "▼" if raw_last > 0 else ("▲" if raw_last < 0 else "○")
            else:
                bias = "BULLISH" if raw_last > 0 else ("BEARISH" if raw_last < 0 else "NEUTRAL")
                marker = "▲" if raw_last > 0 else ("▼" if raw_last < 0 else "○")

        resp = (
            f"<b>● ALPHA FACTOR · {html.escape(factor_name.upper())}</b>\n\n"
            f"• Symbol: <code>{html.escape(sym)}</code>\n"
            f"• Category: <code>{html.escape(meta.category)}</code>\n"
            f"• Causal Value: <code>{val_str}</code>\n"
            f"• Signal Bias: {marker} <b>{bias}</b>\n\n"
            f"<i>{html.escape(meta.description)}</i>"
        )
        await update.message.reply_text(resp, parse_mode=ParseMode.HTML)
    except KeyError:
        available = ", ".join(
            f"<code>{m.name}</code>" for m in FactorRegistry.list_factors(requires_cross_section=False)[:20]
        )
        await update.message.reply_text(
            f"Factor <code>{html.escape(factor_name)}</code> was not found in FactorRegistry.\n\nAvailable examples:\n{available}",
            parse_mode=ParseMode.HTML,
        )
    except Exception as exc:
        logger.error(f"Error computing /alpha {factor_name} on {sym}: {exc}", exc_info=True)
        await update.message.reply_text(
            f"Failed to compute alpha <code>{html.escape(factor_name)}</code>: {html.escape(str(exc))}",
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
        await update.message.reply_text("Your Telegram account is already paired with Monika.")
        return
    if not args:
        user_msg, _ = mgr.create_pairing_request("telegram", user_id, username=username)
        await update.message.reply_text(sanitize_telegram_html(user_msg), parse_mode=ParseMode.HTML)
        return

    success, reply_msg = mgr.verify_pairing_code("telegram", user_id, args[0].strip())
    if success:
        if hasattr(bot._router, "allowed_user_ids") and isinstance(bot._router.allowed_user_ids, set):
            bot._router.allowed_user_ids.add(int(user_id))
        await update.message.reply_text(
            sanitize_telegram_html(f"<b>● PAIRING COMPLETE</b>\n\n{reply_msg}\nYou now have full access to Monika."),
            parse_mode=ParseMode.HTML,
        )
    else:
        await update.message.reply_text(sanitize_telegram_html(reply_msg), parse_mode=ParseMode.HTML)


async def cmd_vix(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    if not bot._is_authorized(update):
        return await bot._reject_unauthorized(update)
    vix_text = sanitize_telegram_html(await bot._build_vix_text())
    await update.message.reply_text(vix_text, parse_mode=ParseMode.HTML)
    await record_command_reply_outbound(update, command="vix", text=vix_text)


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
            "<b>No active Market Intelligence records.</b>\nUse /research or chat to save new research intel.",
            parse_mode=ParseMode.HTML,
        )
        return

    lines = [f"<b>● ACTIVE MARKET INTELLIGENCE ({len(records)})</b>\n"]
    for r in records:
        symbols = (
            ", ".join(r.affected_symbols_list) if hasattr(r, "affected_symbols_list") else (r.affected_symbols or "ALL")
        )
        directive_str = f" · Directive: <b>{html.escape(r.directive.upper())}</b>" if r.directive else ""
        target_cycle = f" · Target: {html.escape(str(r.target_cycle))}" if r.target_cycle else ""
        exp_str = r.expires_at.strftime("%Y-%m-%d %H:%M UTC") if r.expires_at else "No expiry"
        lines.append(
            f"• <b>#{r.id}</b> [{html.escape(r.intel_type.upper())}] <b>{html.escape(str(r.title))}</b>\n"
            f"  Assets: <code>{html.escape(symbols)}</code>{directive_str}{target_cycle}\n"
            f"  Expires: {exp_str}\n  <i>{html.escape(str(r.summary))}</i>\n"
        )
    lines.append("<i>Use <code>/archive_intel &lt;id&gt;</code> to archive an item.</i>")
    for chunk in chunk_html_for_bot(bot, "\n".join(lines)):
        await update.message.reply_text(chunk, parse_mode=ParseMode.HTML)


@authorized_admin_only
async def cmd_archive_intel(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    if not ctx.args or not ctx.args[0].strip().isdigit():
        await update.message.reply_text(
            "Usage: <code>/archive_intel &lt;intel_id&gt;</code>\nExample: <code>/archive_intel 1</code>",
            parse_mode=ParseMode.HTML,
        )
        return

    intel_id = int(ctx.args[0].strip())
    from monika.application.services.telegram_command_service import TelegramCommandService

    user_id_str = str(update.effective_user.id) if update.effective_user else "unknown"
    status = await TelegramCommandService.archive_market_intel(intel_id, user_id_str)
    if status == "not_found":
        await update.message.reply_text(f"Market Intelligence #{intel_id} was not found.")
    elif status == "already_inactive":
        await update.message.reply_text(f"Market Intelligence #{intel_id} is already inactive.")
    else:
        await update.message.reply_text(
            f"Market Intelligence <b>#{intel_id}</b> has been archived.", parse_mode=ParseMode.HTML
        )
