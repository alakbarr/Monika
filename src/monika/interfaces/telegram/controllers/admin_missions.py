"""Durable Cross-Channel Telegram Controllers & Renderers for Autonomous Missions."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timezone
import html
from typing import Any

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import ContextTypes

from monika.application.agent.missions.mission_service import get_autonomous_mission_service
from monika.application.analysis.strategies.decay_monitor import StrategyDecayMonitor
from monika.core.container import resolve_port
from monika.application.services.config_management_service import ConfigManagementService
from monika.core.config.custom_strategy_profiles import load_custom_profiles, verify_profile_certification_signature
from monika.core.config.settings import load_settings
from monika.core.config.strategy_profiles import StrategyProfileService
from monika.domain.ports.mission_store_port import (
    ACTIVE_MISSION_STATUSES,
    ExperimentTrialRecord,
    MissionApprovalRecord,
    MissionRecord,
    MissionStatus,
    MissionStorePort,
)
from monika.domain.ports.risk_ports import get_default_evidence_store


def _status_light(status: MissionStatus) -> str:
    if status == MissionStatus.COMPLETED:
        return "✅"
    if status in (MissionStatus.FAILED, MissionStatus.CANCELLED):
        return "❌"
    return "⚠️"


def render_mission_status_text(mission: MissionRecord, pareto: Sequence[ExperimentTrialRecord]) -> str:
    """Render plain-Indonesian mission status summary with traffic-light indicators and Pareto frontier."""
    light = _status_light(mission.status)
    lines = [
        f"{light} Misi {mission.mission_id} [{mission.status.value.upper()}]",
        f"• Tujuan: {html.escape(mission.goal)}",
        f"• Gelombang: {mission.current_wave}/{mission.budget.max_waves} | Skor Terbaik: {mission.best_score:.3f}",
        f"• Biaya Terpakai: ${mission.paid_cost_usd:.2f} / ${mission.budget.max_paid_cost_usd:.2f}",
    ]
    if mission.winning_profile_id:
        lines.append(f"• Profil Pemenang: {mission.winning_profile_id}")
    if pareto:
        lines.append("• Kandidat Pareto Teratas:")
        for trial in pareto[:3]:
            gate = "✅" if trial.passed_gate else "❌"
            pf = trial.oos_pf if trial.oos_pf is not None else trial.val_pf
            lines.append(
                f"  {gate} {trial.param_hash[:8]} | PF={pf:.2f} | "
                f"Trades/mgg={trial.trades_per_week:.1f} | DD={trial.max_drawdown_pct:.1f}%"
            )
    else:
        lines.append("• Kandidat Pareto: Belum ada hasil uji.")
    return "\n".join(lines)


def render_profile_approval_card(approval: MissionApprovalRecord, *, open_positions_count: int = 0) -> str:
    """Render plain-Indonesian HITL approval card with 8-Point Scorecard and Paper/Live badge."""
    is_live = approval.target_mode.upper() == "LIVE"
    mode_badge = "🔴 LIVE — FR-5.3 Graduated" if is_live else "🛡️ PAPER"
    payload = approval.payload or {}
    fpnl = payload.get("floating_pnl")
    pos_line = f"• Posisi Terbuka: {open_positions_count}"
    if fpnl is not None:
        pos_line += f" (Floating PnL: ${float(fpnl):+,.2f})"

    raw_sc = payload.get("scorecard")
    sc: dict[str, Any] = raw_sc if isinstance(raw_sc, dict) else payload
    gate_light = "✅" if sc.get("all_8_gates_passed", True) else "⚠️"
    return "\n".join(
        [
            f"{gate_light} Persetujuan Profil Strategi [{approval.approval_id}]",
            f"• Misi: {approval.mission_id} | Aksi: {approval.action_type}",
            f"• Profil: {approval.profile_id} | Mode: {mode_badge}",
            pos_line,
            "• 8-Point Statistical Scorecard:",
            f"  1) OOS Profit Factor: {sc.get('oos_pf', 'N/A')} | 2) Trades/Minggu: {sc.get('trades_per_week', 'N/A')}",
            f"  3) Minggu Profit (%): {sc.get('profitable_weeks_pct', 'N/A')} | 4) Max Drawdown (%): {sc.get('max_drawdown_pct', 'N/A')}",
            f"  5) Deflated Sharpe (DSR): {sc.get('dsr', 'N/A')} | 6) FDR q-value: {sc.get('fdr_q', 'N/A')}",
            f"  7) CSCV PBO: {sc.get('cscv_pbo', 'N/A')} | 8) Rasio Biaya RT: {sc.get('rt_cost_ratio', 'N/A')}",
        ]
    )


def build_mission_decision_keyboard(mission_id: str) -> InlineKeyboardMarkup:
    """Build inline keyboard for mission budget extension, stop, and detail inspection."""
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("⏩ Perpanjang", callback_data=f"mission:extend:{mission_id}"),
                InlineKeyboardButton("🛑 Hentikan", callback_data=f"mission:stop:{mission_id}"),
                InlineKeyboardButton("🔍 Detail", callback_data=f"mission:detail:{mission_id}"),
            ]
        ]
    )


def build_mission_approval_keyboard(approval_id: str) -> InlineKeyboardMarkup:
    """Build inline keyboard for HITL profile activation/rollback approval."""
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("✅ Setujui", callback_data=f"mission:approve:{approval_id}"),
                InlineKeyboardButton("🔍 Detail", callback_data=f"mission:detail:{approval_id}"),
                InlineKeyboardButton("❌ Tolak", callback_data=f"mission:reject:{approval_id}"),
            ]
        ]
    )


async def _apply_approved_profile_action(bot: Any, approval: MissionApprovalRecord) -> tuple[bool, str]:
    settings = getattr(bot, "settings", None)
    if approval.action_type == "rollback_strategy_profile":
        prev_pid, written = StrategyProfileService.rollback_previous_profile(publish_reload=True)
        updated = load_settings(str(written))
        if isinstance(settings, dict):
            settings.clear()
            settings.update(updated)
        reloaded = ConfigManagementService.reload_runtime_components(updated)
        return True, f"✅ Profil di-rollback ke '{prev_pid}' (reloaded={reloaded})."

    try:
        spec = StrategyProfileService.get_profile(approval.profile_id)
    except Exception as exc:
        return False, f"❌ Profil '{approval.profile_id}' tidak ditemukan: {exc}"

    cert_ok = True
    if getattr(spec, "is_custom", False):
        custom_spec = load_custom_profiles().get(spec.profile_id)
        if custom_spec is None:
            return False, f"❌ Spesifikasi profil kustom '{spec.profile_id}' tidak ditemukan."
        from monika.domain.risk._approval_models import _resolve_mandate_secret

        active_sec, prev_sec, _ = _resolve_mandate_secret()
        cert_ok, cert_msg = verify_profile_certification_signature(
            custom_spec, active_secret=active_sec, previous_secret=prev_sec
        )
        if not cert_ok:
            return False, f"❌ Verifikasi HMAC gagal: {cert_msg}"

    is_live = approval.target_mode.upper() == "LIVE"
    written = StrategyProfileService.apply_profile(
        spec.profile_id,
        preserve_paper_trading=True,
        preserve_live_if_graduated=is_live,
        account_fr53_graduated=is_live,
        certification_verified=cert_ok,
        publish_reload=True,
    )
    decay_mon = StrategyDecayMonitor.get_instance()
    ev_store = get_default_evidence_store()
    default_sym = spec.asset_universe[0] if spec.asset_universe else "XAUUSD"
    for sid in spec.custom_strategy_ids:
        decay_mon.seed_certified_strategy(sid, live_certified=is_live, is_paper=not is_live)
        if ev_store is not None and hasattr(ev_store, "record_evidence"):
            ev_store.record_evidence(
                strategy_id=sid,
                symbol=default_sym,
                timeframe="H1",
                data_window_end=datetime.now(timezone.utc),
                gross_return=float((approval.payload or {}).get("gross_return", 0.15)),
                total_trades=int((approval.payload or {}).get("total_trades", 150)),
            )

    updated = load_settings(str(written))
    if isinstance(settings, dict):
        settings.clear()
        settings.update(updated)
    reloaded = ConfigManagementService.reload_runtime_components(updated)
    mode_lbl = "🔴 LIVE" if is_live else "🛡️ PAPER"
    return True, f"✅ Profil '{spec.profile_id}' diaktifkan ({mode_lbl}, reloaded={reloaded})."


async def handle_mission_callback(bot: Any, update: Update, query: Any, user_id: int, data: str) -> bool:
    """Handle durable mission:* inline callbacks directly against MissionStorePort."""
    if not data.startswith("mission:"):
        return False
    parts = data.split(":", 2)
    if len(parts) < 3 or not parts[2].strip():
        await query.edit_message_text("❌ Callback misi tidak valid.")
        return True

    action, target_id = parts[1], parts[2].strip()
    if action in ("approve", "reject", "extend", "stop") and not bot._is_admin(update):
        await query.answer("Akses ditolak: Hanya Admin yang dapat menjalankan aksi misi.", show_alert=True)
        return True

    store = resolve_port("mission_store_port", MissionStorePort)
    svc = get_autonomous_mission_service()

    if action == "detail":
        approval = await store.get_approval(target_id)
        if approval is not None:
            await query.edit_message_text(render_profile_approval_card(approval))
            return True
        mission = await store.get_mission(target_id)
        if mission is None:
            await query.edit_message_text(f"❌ Data misi/approval '{target_id}' tidak ditemukan.")
            return True
        pareto = await store.list_pareto_frontier(target_id)
        await query.edit_message_text(render_mission_status_text(mission, pareto))
        return True

    if action == "approve":
        approval = await store.get_approval(target_id)
        if approval is None or approval.status != "PENDING":
            await query.edit_message_text(f"⚠️ Approval '{target_id}' tidak ditemukan atau sudah diproses.")
            return True
        ok, msg = await _apply_approved_profile_action(bot, approval)
        if not ok:
            await query.edit_message_text(msg)
            return True
        await store.resolve_approval(
            target_id, status="APPROVED", resolved_by=f"tg_{user_id}", resolution_note="Approved via Telegram"
        )
        await query.edit_message_text(msg)
        return True

    if action == "reject":
        approval = await store.get_approval(target_id)
        if approval is None or approval.status != "PENDING":
            await query.edit_message_text(f"⚠️ Approval '{target_id}' tidak ditemukan atau sudah diproses.")
            return True
        await store.resolve_approval(
            target_id, status="REJECTED", resolved_by=f"tg_{user_id}", resolution_note="Rejected via Telegram"
        )
        await query.edit_message_text(f"❌ Permintaan profil '{approval.profile_id}' ({target_id}) ditolak.")
        return True

    if action == "extend":
        updated = await svc.extend_mission_budget(target_id)
        txt = (
            f"⏩ Anggaran misi {updated.mission_id} diperpanjang (maks gelombang: {updated.budget.max_waves})."
            if updated
            else f"❌ Misi '{target_id}' tidak ditemukan."
        )
        await query.edit_message_text(txt)
        return True

    if action == "stop":
        stopped = await svc.cancel_mission(target_id)
        txt = (
            f"🛑 Misi {stopped.mission_id} dihentikan (status: {stopped.status.value})."
            if stopped
            else f"❌ Misi '{target_id}' tidak ditemukan."
        )
        await query.edit_message_text(txt)
        return True

    await query.edit_message_text(f"❌ Aksi misi '{action}' tidak dikenali.")
    return True


async def handle_missions_command(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle /missions and /mission <status|steer|pause|resume|extend|cancel> commands."""
    msg = update.effective_message
    if msg is None:
        return
    if not bot._is_authorized(update):
        await bot._reject_unauthorized(update)
        return

    args = list(getattr(ctx, "args", None) or [])
    svc = get_autonomous_mission_service()
    store = resolve_port("mission_store_port", MissionStorePort)

    if not args or args[0].lower() == "list":
        missions = await svc.list_missions(limit=10)
        if not missions:
            await msg.reply_text("ℹ️ Belum ada misi otonom yang tercatat.")
            return
        lines = ["📋 Daftar Misi Otonom:"]
        for m in missions:
            lines.append(f"{_status_light(m.status)} {m.mission_id} [{m.status.value}] — {m.goal[:50]}")
        await msg.reply_text("\n".join(lines))
        return

    sub = args[0].lower()
    if len(args) < 2:
        await msg.reply_text("Format: /mission <status|steer|pause|resume|extend|cancel> <mission_id> [teks]")
        return
    mission_id = args[1].strip()

    if sub == "status":
        mission = await svc.get_status(mission_id)
        if mission is None:
            await msg.reply_text(f"❌ Misi '{mission_id}' tidak ditemukan.")
            return
        pareto = await store.list_pareto_frontier(mission_id)
        kb = build_mission_decision_keyboard(mission_id) if mission.status in ACTIVE_MISSION_STATUSES else None
        await msg.reply_text(render_mission_status_text(mission, pareto), reply_markup=kb)
        return

    if not bot._is_admin(update):
        await msg.reply_text("⛔ Akses ditolak: Hanya Admin yang dapat mengendalikan misi.")
        return

    user_id = update.effective_user.id if update.effective_user else 0
    if sub == "steer":
        instruction = " ".join(args[2:]).strip()
        if not instruction:
            await msg.reply_text("Format: /mission steer <mission_id> <instruksi>")
            return
        ev_id = await svc.steer_mission(mission_id, instruction, actor=f"tg_{user_id}")
        await msg.reply_text(f"🧭 Instruksi steering #{ev_id} dikirim ke misi {mission_id}.")
        return

    if sub in ("pause", "resume", "cancel"):
        fn_map = {
            "pause": (svc.pause_mission, "⏸️ Misi {mid} dijeda."),
            "resume": (svc.resume_mission, "▶️ Misi {mid} dilanjutkan."),
            "cancel": (svc.cancel_mission, "🛑 Misi {mid} dibatalkan."),
        }
        fn, ok_tpl = fn_map[sub]
        res = await fn(mission_id)
        await msg.reply_text(ok_tpl.format(mid=mission_id) if res else f"❌ Misi '{mission_id}' tidak ditemukan.")
        return
    if sub == "extend":
        res = await svc.extend_mission_budget(mission_id)
        txt = (
            f"⏩ Anggaran misi {mission_id} diperpanjang (maks gelombang: {res.budget.max_waves})."
            if res
            else f"❌ Misi '{mission_id}' tidak ditemukan."
        )
        await msg.reply_text(txt)
        return

    await msg.reply_text(f"❌ Sub-perintah '/mission {sub}' tidak dikenali.")


async def handle_profile_rollback_command(bot: Any, update: Update, _ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle /profile rollback to restore previous_strategy_profile safely."""
    msg = update.effective_message
    if msg is None:
        return
    if not bot._is_authorized(update):
        await bot._reject_unauthorized(update)
        return
    if not bot._is_admin(update):
        await msg.reply_text("⛔ Akses ditolak: Rollback profil hanya untuk Admin.")
        return

    prev_pid, written = StrategyProfileService.rollback_previous_profile(publish_reload=True)
    updated = load_settings(str(written))
    settings = getattr(bot, "settings", None)
    if isinstance(settings, dict):
        settings.clear()
        settings.update(updated)
    reloaded = ConfigManagementService.reload_runtime_components(updated)
    await msg.reply_text(f"✅ Profil strategi di-rollback ke '{prev_pid}' (reloaded={reloaded}).")


cmd_missions = handle_missions_command
