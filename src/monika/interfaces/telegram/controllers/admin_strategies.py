"""
Strategy Registry Inspection & Strategy Profile Switching Controllers for Telegram.
"""

from __future__ import annotations

import asyncio
import html
import logging
from pathlib import Path
from typing import Any

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.ext import ContextTypes

from monika.interfaces.telegram.controllers.common import store_nonce

logger = logging.getLogger(__name__)


def _read_rollback_snapshot_sync(cfg_path: Path, bot_settings: Any) -> tuple[dict[str, Any], str | None]:
    from monika.core.config._profile_mode_preserve import resolve_rollback_decision_mode
    from monika.core.config.settings import load_yaml_dict_fast

    pre_cfg = load_yaml_dict_fast(str(cfg_path)) if cfg_path.exists() else {}
    if not pre_cfg.get("trading") and isinstance(bot_settings, dict):
        pre_cfg = bot_settings
    pre_trading = (
        pre_cfg.get("trading", {}) if isinstance(pre_cfg, dict) and isinstance(pre_cfg.get("trading"), dict) else {}
    )
    restore_dm = resolve_rollback_decision_mode(pre_cfg if isinstance(pre_cfg, dict) else {})
    return pre_trading, restore_dm


def _restore_rollback_mode_sync(
    cfg_path: Path,
    pre_trading: dict[str, Any],
    restore_dm: str | None,
) -> dict[str, Any] | None:
    from monika.core.config._profile_mode_preserve import normalize_decision_mode
    from monika.core.config.atomic_writer import AtomicConfigWriter
    from monika.core.config.settings import load_settings, load_yaml_dict_fast

    if restore_dm is None or not cfg_path.exists():
        return None
    post_cfg = load_yaml_dict_fast(str(cfg_path))
    post_trading = post_cfg.get("trading", {}) if isinstance(post_cfg, dict) else {}
    if not isinstance(post_trading, dict):
        return None
    post_dm = normalize_decision_mode(post_trading.get("decision_mode"))
    pre_dm = normalize_decision_mode(pre_trading.get("decision_mode"))
    mutated = post_trading.get("strategy_profile") != pre_trading.get("strategy_profile") or post_dm != pre_dm
    if not mutated or post_dm == restore_dm:
        return None
    restore_patch: dict[str, Any] = {"decision_mode": restore_dm}
    if post_dm is not None:
        restore_patch["previous_decision_mode"] = post_dm
    AtomicConfigWriter.update_in_place(cfg_path, {"trading": restore_patch})
    return load_settings(str(cfg_path))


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
        from monika.core.config._profile_mode_preserve import (
            HF9_SLEEVE_IDS,
            extract_dual_track_budgets,
            format_dual_track_budget_line,
        )
        from monika.core.config.trading_mode import resolve_trading_mode

        trading_cfg = settings.get("trading", {}) if isinstance(settings, dict) else {}
        risk_cfg = trading_cfg.get("risk", {}) if isinstance(trading_cfg, dict) else {}
        is_paper = resolve_trading_mode(settings).is_paper
        budgets = extract_dual_track_budgets(settings)
        active_profile = html.escape(str(trading_cfg.get("strategy_profile") or "penta_multi_asset"))
        decision_mode = html.escape(str(budgets["decision_mode"]))
        ai_engine = html.escape(str(trading_cfg.get("ai_engine") or "macro_regime_council"))
        strats_cfg = trading_cfg.get("edge_strategy", {}).get("strategies", {})
        budget_line = html.escape(format_dual_track_budget_line(settings))

        lines = [
            "<b>● ACTIVE STRATEGY CONFIGURATION &amp; REGISTRY</b>\n"
            f"• Active Profile: <code>{active_profile}</code> · Mode: <code>{decision_mode}</code> · Engine: <code>{ai_engine}</code>\n"
            f"• Execution: <b>{'PAPER' if is_paper else 'LIVE'}</b> · Risk/Trade: <b>{risk_cfg.get('risk_percent_per_trade', 1.25)}%</b>\n"
            f"• Dual-Track Budgets: <code>{budget_line}</code>\n"
        ]
        all_ids = list(HF9_SLEEVE_IDS) + [s for s in StrategyRegistry.list_strategies() if s not in HF9_SLEEVE_IDS]
        lines.append("<b>Core HF9 (8 Sleeves) &amp; Registered Edge Strategies</b>")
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
        from monika.core.config.trading_mode import resolve_trading_mode

        trading_cfg = settings.get("trading", {}) if isinstance(settings, dict) else {}
        is_paper = resolve_trading_mode(settings).is_paper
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
        from monika.core.config.settings import resolve_config_path
        from monika.interfaces.telegram.controllers.admin_missions import handle_profile_rollback_command

        cfg_path = Path(resolve_config_path())
        pre_trading, restore_dm = await asyncio.to_thread(
            _read_rollback_snapshot_sync, cfg_path, getattr(bot, "settings", None)
        )
        await handle_profile_rollback_command(bot, update, ctx)
        refreshed = await asyncio.to_thread(_restore_rollback_mode_sync, cfg_path, pre_trading, restore_dm)
        if refreshed is not None and hasattr(bot, "settings") and isinstance(bot.settings, dict):
            bot.settings.clear()
            bot.settings.update(refreshed)
        return

    from monika.core.config._profile_mode_preserve import (
        normalize_decision_mode,
        resolve_preserved_decision_mode,
    )

    force_flag = any(a in ("-y", "--force") for a in args)
    clean_args = [a for a in args if a not in ("-y", "--force")]
    target_name = clean_args[0] if clean_args else ""
    dm_arg = clean_args[1].strip().lower() if len(clean_args) > 1 else None

    try:
        spec = StrategyProfileService.get_profile(target_name)
    except ValueError as err:
        await update.message.reply_text(f"Invalid profile: {err}")
        return

    explicit_dm: DecisionMode | None = None
    if dm_arg is not None:
        explicit_dm = normalize_decision_mode(dm_arg)
        if explicit_dm is None:
            await update.message.reply_text(
                f"Invalid decision_mode: <code>{html.escape(dm_arg)}</code>. Choose <code>quant_profile</code>, <code>hybrid</code>, or <code>ai_only</code>.",
                parse_mode=ParseMode.HTML,
            )
            return

    if explicit_dm is not None:
        dm_override: DecisionMode | None = explicit_dm
    else:
        curr_settings = (
            bot.settings
            if hasattr(bot, "settings") and isinstance(bot.settings, dict) and bot.settings
            else load_settings()
        )
        dm_override = resolve_preserved_decision_mode(curr_settings)
    eff_dm = dm_override or spec.decision_mode
    if not force_flag:
        uid = update.effective_user.id if update.effective_user else 0
        nonce = store_nonce(
            bot,
            user_id=uid,
            payload={
                "action": "profile",
                "profile_id": spec.profile_id,
                "decision_mode": explicit_dm,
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
        applied_dm = (
            str(updated.get("trading", {}).get("decision_mode") or eff_dm) if isinstance(updated, dict) else eff_dm
        )
        await update.message.reply_text(
            f"Active profile updated to <code>{html.escape(spec.profile_id)}</code> "
            f"(decision_mode=<code>{html.escape(applied_dm)}</code>, paper/live preserved).",
            parse_mode=ParseMode.HTML,
        )
    except Exception as exc:
        logger.error(f"Profile switch error: {exc}", exc_info=True)
        await update.message.reply_text(f"Failed to apply strategy profile: {exc}")
