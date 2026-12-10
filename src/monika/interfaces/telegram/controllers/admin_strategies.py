"""
Strategy Registry Inspection & Strategy Profile Switching Controllers for Telegram.
"""

from __future__ import annotations

import html
import logging
from typing import Any

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.ext import ContextTypes

from monika.interfaces.telegram.controllers.common import store_nonce

logger = logging.getLogger(__name__)


async def cmd_strategies(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    if not bot._is_authorized(update):
        return await bot._reject_unauthorized(update)

    from monika.application.analysis.strategies import load_all_strategies
    from monika.application.analysis.strategies.registry import StrategyRegistry

    load_all_strategies()
    from monika.application.services.telegram_command_service import TelegramCommandService
    from monika.core.config.settings import load_settings

    try:
        settings = (
            bot.settings
            if hasattr(bot, "settings") and isinstance(bot.settings, dict) and bot.settings
            else load_settings()
        )
        trading_cfg = settings.get("trading", {}) if isinstance(settings, dict) else {}
        risk_cfg = trading_cfg.get("risk", {}) if isinstance(trading_cfg, dict) else {}
        pt_cfg = (trading_cfg.get("paper_trading") if isinstance(trading_cfg, dict) else None) or (
            settings.get("paper_trading") if isinstance(settings, dict) else {}
        )
        is_paper = bool(pt_cfg.get("enabled", True)) if isinstance(pt_cfg, dict) else True
        active_profile = html.escape(str(trading_cfg.get("strategy_profile") or "penta_multi_asset"))
        decision_mode = html.escape(str(trading_cfg.get("decision_mode") or "hybrid"))
        ai_engine = html.escape(str(trading_cfg.get("ai_engine") or "macro_regime_council"))
        strats_cfg = trading_cfg.get("edge_strategy", {}).get("strategies", {})

        lines = [
            "<b>● ACTIVE STRATEGY CONFIGURATION &amp; REGISTRY</b>\n"
            f"• Active Profile: <code>{active_profile}</code> · Mode: <code>{decision_mode}</code> · Engine: <code>{ai_engine}</code>\n"
            f"• Execution: <b>{'PAPER' if is_paper else 'LIVE'}</b> · Risk/Trade: <b>{risk_cfg.get('risk_percent_per_trade', 1.25)}%</b>\n"
        ]
        core_ids = (
            "connors_rsi2_equity",
            "index_ibs_pullback",
            "metals_donchian_trend",
            "crypto_donchian_h4",
            "equity_intraday_gap_fade",
        )
        all_ids = list(core_ids) + [s for s in StrategyRegistry.list_strategies() if s not in core_ids]
        lines.append("<b>Core &amp; Registered Edge Strategies</b>")
        for sid in all_ids[:12]:
            scfg = strats_cfg.get(sid, {}) if isinstance(strats_cfg, dict) else {}
            enabled = bool(scfg.get("enabled", decision_mode != "ai_only")) if isinstance(scfg, dict) else False
            tier = StrategyRegistry.get_tier(sid).value
            badge = "ON" if enabled else "OFF"
            lines.append(f"• <code>{html.escape(sid)}</code> [<b>{badge}</b>] ({html.escape(tier)})")
        lines.append("")

        rules = await TelegramCommandService.get_playbook_attributions(limit=10)
        if rules:
            lines.append("<b>Empirical Playbook Rules</b>")
            for rule in rules:
                wr = (rule.win_rate or 0.0) * 100
                pnl = rule.total_pnl or 0.0
                pnl_fmt = f"+${pnl:,.2f}" if pnl >= 0 else f"-${abs(pnl):,.2f}"
                rule_snippet = (rule.rule_text[:90] + "...") if len(rule.rule_text) > 90 else rule.rule_text
                safe_sym = html.escape(str(rule.symbol or ""))
                safe_status = html.escape(str(rule.status or "").upper())
                safe_rule = html.escape(rule_snippet or "")
                lines.append(
                    f"• <b>[{safe_sym}]</b> <code>{safe_status}</code>: <i>{safe_rule}</i> "
                    f"(WR: <b>{wr:.1f}%</b> · PnL: <code>{pnl_fmt}</code>)"
                )
        else:
            lines.append("<i>No additional empirical playbook rules stored yet. Use /profile to select a profile.</i>")
        await update.message.reply_text("\n".join(lines), parse_mode=ParseMode.HTML)
    except Exception as e:
        logger.error(f"Error retrieving strategies: {e}", exc_info=True)
        await update.message.reply_text(f"Failed to load strategy list: {e}")


async def cmd_profile(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """Inspect or switch quant strategy profile (/profile [penta_multi_asset|rollback] [hybrid|quant_profile|ai_only] [-y])."""
    if not update.message:
        return
    if not bot._is_authorized(update):
        return await bot._reject_unauthorized(update)

    from monika.core.config.settings import load_settings
    from monika.core.config.strategy_profiles import DecisionMode, StrategyProfileService

    args = list(ctx.args or [])
    if not args:
        settings = (
            bot.settings
            if hasattr(bot, "settings") and isinstance(bot.settings, dict) and bot.settings
            else load_settings()
        )
        trading_cfg = settings.get("trading", {}) if isinstance(settings, dict) else {}
        pt_cfg = (trading_cfg.get("paper_trading") if isinstance(trading_cfg, dict) else None) or (
            settings.get("paper_trading") if isinstance(settings, dict) else {}
        )
        is_paper = bool(pt_cfg.get("enabled", True)) if isinstance(pt_cfg, dict) else True
        active_p = str(trading_cfg.get("strategy_profile") or "penta_multi_asset")
        active_dm = str(trading_cfg.get("decision_mode") or "hybrid")

        lines = [
            "<b>● SELECTABLE STRATEGY PROFILES</b>\n"
            f"Active: <code>{html.escape(active_p)}</code> · Mode: <code>{html.escape(active_dm)}</code> · "
            f"Trading: <b>{'PAPER' if is_paper else 'LIVE'}</b>\n"
        ]
        for prof in StrategyProfileService.list_profiles():
            mark = "● " if prof.profile_id == active_p else "○ "
            lines.append(
                f"{mark}<code>{html.escape(prof.profile_id)}</code> — {html.escape(prof.short_name)}\n"
                f"  Trades/yr: {html.escape(prof.expected_trades_per_year)} · WR: {html.escape(prof.expected_win_rate_pct)} · "
                f"CAGR: {html.escape(prof.expected_cagr_pct)} · MaxDD: {html.escape(prof.expected_max_dd_pct)}"
            )
        lines.append(
            "\nSwitch examples (Admin): <code>/profile penta_multi_asset</code>, <code>/profile penta hybrid</code>, or <code>/profile rollback</code>"
        )
        await update.message.reply_text("\n".join(lines), parse_mode=ParseMode.HTML)
        return

    if not bot._is_admin(update):
        return await bot._reject_non_admin(update)

    if args and args[0].strip().lower() == "rollback":
        from monika.interfaces.telegram.controllers.admin_missions import handle_profile_rollback_command

        await handle_profile_rollback_command(bot, update, ctx)
        return

    force_flag = any(a in ("-y", "--force") for a in args)
    clean_args = [a for a in args if a not in ("-y", "--force")]
    target_name = clean_args[0] if clean_args else ""
    dm_arg = clean_args[1].strip().lower() if len(clean_args) > 1 else None

    try:
        spec = StrategyProfileService.get_profile(target_name)
    except ValueError as err:
        await update.message.reply_text(f"Invalid profile: {err}")
        return

    dm_override: DecisionMode | None = None
    if dm_arg is not None:
        if dm_arg == "quant_profile":
            dm_override = "quant_profile"
        elif dm_arg == "hybrid":
            dm_override = "hybrid"
        elif dm_arg == "ai_only":
            dm_override = "ai_only"
        else:
            await update.message.reply_text(
                f"Invalid decision_mode: <code>{html.escape(dm_arg)}</code>. Choose <code>quant_profile</code>, <code>hybrid</code>, or <code>ai_only</code>.",
                parse_mode=ParseMode.HTML,
            )
            return

    eff_dm = dm_override or spec.decision_mode
    if not force_flag:
        uid = update.effective_user.id if update.effective_user else 0
        nonce = store_nonce(
            bot,
            user_id=uid,
            payload={
                "action": "profile",
                "profile_id": spec.profile_id,
                "decision_mode": eff_dm if dm_override is not None else None,
            },
        )
        keyboard = InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton("Confirm Profile", callback_data=f"profile:confirm:{nonce}"),
                    InlineKeyboardButton("Cancel", callback_data="cancel"),
                ]
            ]
        )
        await update.message.reply_text(
            f"<b>▲ CONFIRMATION REQUIRED · STRATEGY PROFILE</b>\n\n"
            f"• Profile: <code>{html.escape(spec.profile_id)}</code> ({html.escape(spec.short_name)})\n"
            f"• Decision Mode: <code>{html.escape(eff_dm)}</code>\n"
            f"• Safety: <code>paper_trading.enabled</code> will remain preserved.\n\n"
            "Apply this strategy profile configuration?",
            parse_mode=ParseMode.HTML,
            reply_markup=keyboard,
        )
        return

    try:
        from monika.application.services.config_management_service import ConfigManagementService

        written = StrategyProfileService.apply_profile(
            spec.profile_id,
            decision_mode_override=dm_override,
            preserve_paper_trading=True,
            publish_reload=True,
        )
        updated = load_settings(str(written))
        if hasattr(bot, "settings") and isinstance(bot.settings, dict):
            bot.settings.clear()
            bot.settings.update(updated)
        ConfigManagementService.reload_runtime_components(updated)
        await update.message.reply_text(
            f"Active profile updated to <code>{html.escape(spec.profile_id)}</code> "
            f"(decision_mode=<code>{html.escape(eff_dm)}</code>, paper/live preserved).",
            parse_mode=ParseMode.HTML,
        )
    except Exception as exc:
        logger.error(f"Profile switch error: {exc}", exc_info=True)
        await update.message.reply_text(f"Failed to apply strategy profile: {exc}")
