# ==============================================================================
# File: interfaces/telegram/command_router.py
# Description: SSOT CommandRegistry, Auth Wrappers, Help Builder & Keyboards
# ==============================================================================

"""Single Source of Truth for Telegram commands, authorization guards, /help text, and keyboards."""

from __future__ import annotations

import inspect
import logging
import os
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from enum import Enum
from functools import wraps
from typing import Any, Optional

from telegram import BotCommand, InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import CommandHandler, ContextTypes

logger = logging.getLogger("TradingAgent.CommandRouter")


class CommandType(Enum):
    DIRECT = "direct"
    CHAT = "chat"
    ADMIN = "admin"


@dataclass(frozen=True)
class CommandSpec:
    """Single Source of Truth metadata for one Telegram slash command."""

    name: str
    handler_attr: str
    help_text: str
    admin_only: bool = False
    command_type: CommandType = CommandType.DIRECT
    bypass_guards: bool = False
    allow_unauthorized: bool = False
    aliases: tuple[str, ...] = ()
    menu_description: str = ""


class CommandRegistry:
    """Central SSOT registry producing PTB handlers, /help docs, BotCommand menus, and auth wrappers."""

    def __init__(self, specs: tuple[CommandSpec, ...]) -> None:
        self._specs: tuple[CommandSpec, ...] = specs
        self._by_name: dict[str, CommandSpec] = {}
        for spec in specs:
            self._by_name[spec.name] = spec
            for alias in spec.aliases:
                self._by_name[alias] = spec

    @property
    def specs(self) -> tuple[CommandSpec, ...]:
        return self._specs

    def get(self, name: str) -> Optional[CommandSpec]:
        return self._by_name.get(name.lower().lstrip("/"))

    def build_direct_commands_map(self) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        for name, spec in self._by_name.items():
            out[name] = {
                "type": spec.command_type,
                "admin_only": spec.admin_only,
                "bypass_guards": spec.bypass_guards,
            }
        return out

    def build_command_help_map(self) -> dict[str, str]:
        out: dict[str, str] = {}
        for spec in self._specs:
            if spec.help_text:
                out[spec.name] = spec.help_text
        out["(any text)"] = "[Chat] Diskusi dengan asisten AI terkait pasar dan trading"
        return out

    def build_bot_commands(self) -> list[BotCommand]:
        cmds: list[BotCommand] = []
        for spec in self._specs:
            if spec.menu_description:
                cmds.append(BotCommand(spec.name, spec.menu_description[:256]))
        return cmds

    @staticmethod
    def wrap_handler(
        bot: Any,
        spec: CommandSpec,
        raw_handler: Callable[[Update, ContextTypes.DEFAULT_TYPE], Coroutine[Any, Any, Any]],
    ) -> Callable[[Update, ContextTypes.DEFAULT_TYPE], Coroutine[Any, Any, Any]]:
        """Enforce authorization & admin RBAC automatically around every registered handler."""

        @wraps(raw_handler)
        async def _guarded(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> Any:
            if not spec.allow_unauthorized:
                is_auth_fn = getattr(bot, "_is_authorized", None)
                if callable(is_auth_fn) and not is_auth_fn(update):
                    reject_fn = getattr(bot, "_reject_unauthorized", None)
                    if callable(reject_fn):
                        maybe_coro = reject_fn(update)
                        if inspect.isawaitable(maybe_coro):
                            return await maybe_coro
                    return None
                if spec.admin_only:
                    is_admin_fn = getattr(bot, "_is_admin", None)
                    if callable(is_admin_fn) and not is_admin_fn(update):
                        msg = getattr(update, "effective_message", None) or getattr(update, "message", None)
                        if msg is not None:
                            await msg.reply_text("Forbidden: Perintah ini khusus Administrator.")
                        return None
            return await raw_handler(update, ctx)

        return _guarded

    def register_ptb_handlers(self, app: Any, bot: Any) -> int:
        """Register every CommandSpec and alias onto the PTB Application with RBAC wrappers."""
        registered = 0
        for spec in self._specs:
            raw_handler = getattr(bot, spec.handler_attr, None)
            if raw_handler is None:
                logger.warning("[CommandRegistry] Missing handler '%s' on %s", spec.handler_attr, type(bot).__name__)
                continue
            wrapped = self.wrap_handler(bot, spec, raw_handler)
            for cmd_name in (spec.name, *spec.aliases):
                app.add_handler(CommandHandler(cmd_name, wrapped))
                registered += 1
        return registered


DEFAULT_COMMAND_SPECS: tuple[CommandSpec, ...] = (
    CommandSpec("start", "_cmd_start", "", menu_description="Mulai & cek status bot"),
    CommandSpec("help", "_cmd_help", "", menu_description="Tampilkan daftar perintah"),
    CommandSpec(
        "status",
        "_cmd_status",
        "[Status] Tampilkan status agent, posisi aktif, dan state risiko",
        menu_description="Status agent & risiko",
    ),
    CommandSpec(
        "positions",
        "_cmd_positions",
        "[Posisi] Daftar semua posisi terbuka beserta PnL",
        menu_description="Daftar posisi terbuka",
    ),
    CommandSpec("brief", "_cmd_brief", "[Brief] Ringkasan fundamental terkini dari analisis AI"),
    CommandSpec("analysis", "_cmd_analysis", "[Analisis] Analisis terkini untuk simbol: /analysis <symbol>"),
    CommandSpec("pipeline", "_cmd_pipeline", "[Pipeline] Ringkasan alur graf DAG LangGraph dan status node pipeline"),
    CommandSpec("history", "_cmd_history", "[Riwayat] 10 aktivitas terakhir"),
    CommandSpec(
        "risk",
        "_cmd_risk",
        "[Risiko] Status risiko terkini (PnL harian, drawdown)",
        menu_description="Telemetry risiko harian",
    ),
    CommandSpec("vix", "_cmd_vix", "[VIX] Data VIX terkini"),
    CommandSpec("tokens", "_cmd_tokens", "[Token] Penggunaan token API AI hari ini"),
    CommandSpec("report", "_cmd_report", "[Laporan] Ringkasan mingguan PnL dan performa"),
    CommandSpec(
        "tearsheet", "_cmd_tearsheet", "[Tearsheet] Institutional quant tearsheet & risk metrics: /tearsheet [days]"
    ),
    CommandSpec("stats", "_cmd_stats", "[Statistik] Statistik performa paper trading"),
    CommandSpec("cost", "_cmd_cost", "[Biaya] Laporan biaya API dan proyeksi bulanan"),
    CommandSpec("credits", "_cmd_credits", "[Credits] Cek status saldo dan sisa kredit OpenRouter / LLM"),
    CommandSpec("edge", "_cmd_edge", "[Edge] Metrik statistical edge dan scoring aset"),
    CommandSpec("calibration", "_cmd_calibration", "[Kalibrasi] Status kalibrasi dan batas kepercayaan"),
    CommandSpec("intel", "_cmd_intel", "[Intel] Daftar intelijen pasar aktif yang disimpan operator"),
    CommandSpec(
        "archive_intel",
        "_cmd_archive_intel",
        "[Admin] Arsipkan intelijen pasar berdasarkan ID: /archive_intel <id>",
        admin_only=True,
        command_type=CommandType.ADMIN,
    ),
    CommandSpec("regime", "_cmd_regime", "[Rezim] Deteksi rezim makro dan volatilitas terkini"),
    CommandSpec("audit", "_cmd_audit", "[Audit] Jejak audit penalaran trade: /audit <ticket>"),
    CommandSpec(
        "pause",
        "_cmd_pause",
        "[Admin] Pause eksekusi trading baru",
        admin_only=True,
        command_type=CommandType.ADMIN,
        bypass_guards=True,
    ),
    CommandSpec(
        "resume", "_cmd_resume", "[Admin] Resume eksekusi trading", admin_only=True, command_type=CommandType.ADMIN
    ),
    CommandSpec(
        "suspend",
        "_cmd_suspend",
        "[Admin] Tangguhkan simbol trading: /suspend <symbol> <durasi> [alasan]",
        admin_only=True,
        command_type=CommandType.ADMIN,
    ),
    CommandSpec(
        "unsuspend",
        "_cmd_unsuspend",
        "[Admin] Buka blokir aset tersuspensi: /unsuspend <symbol|all>",
        admin_only=True,
        command_type=CommandType.ADMIN,
    ),
    CommandSpec(
        "kill",
        "_cmd_kill",
        "[Admin] DARURAT: Tutup semua posisi segera",
        admin_only=True,
        command_type=CommandType.ADMIN,
        bypass_guards=True,
        menu_description="Emergency Kill-Switch",
    ),
    CommandSpec(
        "emergency",
        "_cmd_emergency",
        "[Admin] Mode darurat dan evaluasi risiko sistem",
        admin_only=True,
        command_type=CommandType.ADMIN,
        bypass_guards=True,
    ),
    CommandSpec(
        "close",
        "_cmd_close",
        "[Admin] Tutup posisi tertentu: /close <ticket>",
        admin_only=True,
        command_type=CommandType.ADMIN,
    ),
    CommandSpec(
        "closeall",
        "_cmd_closeall",
        "[Close All] Tutup seluruh posisi aktif",
        admin_only=True,
        command_type=CommandType.ADMIN,
        bypass_guards=True,
    ),
    CommandSpec(
        "override",
        "_cmd_override",
        "[Override] Ubah parameter risiko (misal: /override max_risk 1.5)",
        admin_only=True,
        command_type=CommandType.ADMIN,
    ),
    CommandSpec(
        "run", "_cmd_run", "[Admin] Paksa eksekusi siklus analisis", admin_only=True, command_type=CommandType.ADMIN
    ),
    CommandSpec(
        "backtest",
        "_cmd_backtest",
        "[Admin] Jalankan historical backtest: /backtest <days>",
        admin_only=True,
        command_type=CommandType.ADMIN,
    ),
    CommandSpec(
        "approvals",
        "_cmd_approvals",
        "[Admin] Daftar antrian trade & system approval proposal pending",
        admin_only=True,
        command_type=CommandType.ADMIN,
    ),
    CommandSpec(
        "approve",
        "_cmd_approve",
        "[Admin] Eksekusi proposal trade: /approve <analysis_id>",
        admin_only=True,
        command_type=CommandType.ADMIN,
    ),
    CommandSpec(
        "reject",
        "_cmd_reject",
        "[Admin] Tolak proposal trade: /reject <analysis_id>",
        admin_only=True,
        command_type=CommandType.ADMIN,
    ),
    CommandSpec(
        "steer",
        "_cmd_steer",
        "[Admin] Pandu analisis in-flight secara real-time: /steer <symbol> <instruksi>",
        admin_only=True,
        command_type=CommandType.ADMIN,
    ),
    CommandSpec(
        "interrupt", "_cmd_interrupt", "[Interrupt] Hentikan eksekusi AI turn yang sedang berjalan", bypass_guards=True
    ),
    CommandSpec("resume_proposals", "_cmd_resume_proposals", "[Proposals] Aktifkan kembali auto-proposals trade"),
    CommandSpec("calendar", "_cmd_calendar", "[Kalender] Event ekonomi makro mendatang: /calendar [currency]"),
    CommandSpec("skills", "_cmd_skills", "[Skills] Daftar autonomous skills & playbooks AI yang terdaftar"),
    CommandSpec("plugins", "_cmd_plugins", "[Plugins] Daftar plugin & interaktif ON/OFF toggle keyboard"),
    CommandSpec("plugin_catalog", "_cmd_plugin_catalog", "[Katalog] Marketplace & install plugin resmi/komunitas"),
    CommandSpec(
        "plugin_install",
        "_cmd_plugin_install",
        "[Admin] Install plugin via pip: /plugin_install <pkg_name>",
        admin_only=True,
        command_type=CommandType.ADMIN,
    ),
    CommandSpec(
        "plugin_uninstall",
        "_cmd_plugin_uninstall",
        "[Admin] Uninstall plugin: /plugin_uninstall <pkg_name>",
        admin_only=True,
        command_type=CommandType.ADMIN,
    ),
    CommandSpec(
        "plugin_toggle",
        "_cmd_plugin_toggle",
        "[Admin] Toggle aktif/nonaktif plugin: /plugin_toggle <id>",
        admin_only=True,
        command_type=CommandType.ADMIN,
    ),
    CommandSpec("memory", "_cmd_memory", "[Memory] Cari atau tampilkan refleksi & pelajaran trading: /memory [query]"),
    CommandSpec(
        "strategies", "_cmd_strategies", "[Strategi] Daftar profil & strategi kuantitatif aktif (Core + Playbooks)"
    ),
    CommandSpec(
        "profile",
        "_cmd_profile",
        "[Admin] Pilih profil strategi quant (/profile [a|b|c|ai_only] [hybrid|quant_profile])",
        admin_only=True,
        command_type=CommandType.ADMIN,
    ),
    CommandSpec("risk_deep", "_cmd_risk_deep", "[Risk Deep] Evaluasi 22-point deterministic scorecard & token budget"),
    CommandSpec(
        "trailing",
        "_cmd_trailing",
        "[Trailing] Status & override trailing stop ATR posisi aktif (Admin)",
        admin_only=True,
        command_type=CommandType.ADMIN,
    ),
    CommandSpec(
        "reconcile",
        "_cmd_reconcile",
        "[Admin] Rekonsiliasi sinkronisasi posisi MT5 vs Database",
        admin_only=True,
        command_type=CommandType.ADMIN,
    ),
    CommandSpec("fedwatch", "_cmd_fedwatch", "[FedWatch] Probabilitas keputusan suku bunga FOMC (CME FedWatch)"),
    CommandSpec("yields", "_cmd_yields", "[Yields] Kurva yield US Treasury & 2s10s spread inversion"),
    CommandSpec(
        "macro_weekly",
        "_cmd_macro_weekly",
        "[Macro] Ringkasan rilis makro ekonomi mingguan: /macro_weekly [days]",
        aliases=("weekly_macro",),
    ),
    CommandSpec("fear_greed", "_cmd_fear_greed", "[Fear & Greed] Sentimen pasar dan klasifikasi (Alternative.me)"),
    CommandSpec("cot", "_cmd_cot", "[COT] Positioning institusional CFTC Commitments of Traders: /cot [market_code]"),
    CommandSpec("playbooks", "_cmd_playbooks", "[Playbooks] Status FSM, win rate, dan cooldown playbooks"),
    CommandSpec(
        "rollback",
        "_cmd_rollback",
        "[Rollback] 1-click rollback playbook ke versi sebelumnya: /rollback <name>",
        admin_only=True,
        command_type=CommandType.ADMIN,
    ),
    CommandSpec(
        "crystallized", "_cmd_crystallized", "[Crystallized] Daftar skill procedural hasil closed-loop learning"
    ),
    CommandSpec(
        "cron",
        "_cmd_cron",
        "[Cron] Jadwal tugas otomatis & cron expressions: /cron",
        admin_only=True,
        command_type=CommandType.ADMIN,
    ),
    CommandSpec(
        "counterfactual",
        "_cmd_counterfactual",
        "[Counterfactual] Simulasi trade 'what-if' bila SL/TP berbeda: /counterfactual <id>",
    ),
    CommandSpec(
        "chronicle", "_cmd_chronicle", "[Chronicle] Narasi ringkasan pasar bulanan historis: /chronicle [month] [year]"
    ),
    CommandSpec(
        "monte_carlo",
        "_cmd_monte_carlo",
        "[Monte Carlo] Simulasi risiko drawdown & ruin bootstrap 1,000 run",
        aliases=("montecarlo",),
    ),
    CommandSpec(
        "export_chat",
        "_cmd_export_chat",
        "[Export] Ekspor riwayat percakapan format ShareGPT JSON",
        aliases=("export",),
    ),
    CommandSpec("undo", "_cmd_undo", "[Undo] Hapus giliran obrolan terakhir dari konteks AI"),
    CommandSpec(
        "reset",
        "_cmd_reset",
        "[Reset] Bersihkan riwayat chat dan reset memori sesi obrolan: /reset",
        command_type=CommandType.ADMIN,
        aliases=("clear_session", "new"),
    ),
    CommandSpec(
        "backup",
        "_cmd_backup",
        "[Admin] Buat snapshot backup database manual: /backup",
        admin_only=True,
        command_type=CommandType.ADMIN,
    ),
    CommandSpec(
        "stress_test",
        "_cmd_stress_test",
        "[Stress Test] Uji ketahanan feed & spread ekstrem: /stress_test [symbol]",
        aliases=("stresstest",),
    ),
    CommandSpec(
        "model",
        "_cmd_model",
        "[Model] Model routing hot-swap: /model [set <role> <model>|reset]",
        admin_only=True,
        command_type=CommandType.ADMIN,
    ),
    CommandSpec(
        "pair", "_cmd_pair", "[Pair] Pairing DM Telegram dengan Monika via kode OTP konsol", allow_unauthorized=True
    ),
    CommandSpec("cancel", "_cmd_cancel", "", admin_only=True, command_type=CommandType.ADMIN),
    CommandSpec("account", "_cmd_account", "[Account] Ringkasan akun broker MT5 & margin"),
    CommandSpec("tasks", "_cmd_tasks", "[Tasks] Status antrian background task"),
    CommandSpec("debate", "_cmd_debate", "[Debate] Ringkasan argumen bull/bear & verdict terakhir"),
    CommandSpec("chart", "_cmd_chart", "[Chart] Buat grafik candlestick OHLCV teknikal: /chart <simbol> [timeframe]"),
    CommandSpec("smc", "_cmd_smc", "[SMC] Visualisasi zona Smart Money Concepts (OB & FVG): /smc <simbol> [timeframe]"),
    CommandSpec("orders", "_cmd_orders", "[Orders] Daftar pending order MT5 aktif & tombol pembatalan"),
    CommandSpec(
        "factors", "_cmd_factors", "[Factors] Rincian faktor konfluensi dan scoring multi-timeframe: /factors <simbol>"
    ),
    CommandSpec("alpha", "_cmd_alpha", "[Alpha] Evaluasi sinyal Alpha Zoo kuantitatif: /alpha <simbol> <factor_name>"),
    # Chat-routed model hint aliases
    CommandSpec(
        "research",
        "_handle_chat",
        "[Research] Riset mendalam ad-hoc & intelijen pasar: /research <topik>",
        command_type=CommandType.CHAT,
    ),
    CommandSpec(
        "fast",
        "_handle_chat",
        "",
        command_type=CommandType.CHAT,
        aliases=("quick", "medium", "mid", "analyze", "analisis"),
    ),
)

COMMAND_REGISTRY = CommandRegistry(DEFAULT_COMMAND_SPECS)
DIRECT_COMMANDS: dict[str, dict[str, Any]] = {
    **COMMAND_REGISTRY.build_direct_commands_map(),
    "fuzzy_suggest": {"type": CommandType.DIRECT, "admin_only": False, "bypass_guards": False},
}
COMMAND_HELP: dict[str, str] = COMMAND_REGISTRY.build_command_help_map()


class CommandRouter:
    """Authorization guard, SSOT help renderer, and Telegram inline keyboard factory."""

    def __init__(
        self,
        admin_chat_id: Optional[int] = None,
        allowed_user_ids: Optional[set[int]] = None,
    ) -> None:
        raw_admin = admin_chat_id or os.getenv("TELEGRAM_ADMIN_CHAT_ID")
        self.admin_chat_id: Optional[int] = int(raw_admin) if raw_admin else None

        raw_allowed = allowed_user_ids
        if raw_allowed is None:
            env_val = os.getenv("TELEGRAM_ALLOWED_USERS", "")
            if env_val.strip():
                raw_allowed = {int(x.strip()) for x in env_val.split(",") if x.strip()}
            else:
                raw_allowed = set()
        self.allowed_user_ids: set[int] = raw_allowed

        if self.admin_chat_id and not self.allowed_user_ids:
            self.allowed_user_ids = {self.admin_chat_id}

    def is_authorized(self, user_id: int) -> bool:
        """Return True if user_id is in whitelist or completed out-of-band pairing."""
        if self.allowed_user_ids and user_id in self.allowed_user_ids:
            return True
        try:
            from monika.application.services.pairing_service import get_pairing_manager

            if get_pairing_manager().is_user_paired("telegram", str(user_id)):
                return True
        except Exception:
            pass
        return False

    def is_admin(self, user_id: int) -> bool:
        """Return True if user_id matches TELEGRAM_ADMIN_CHAT_ID."""
        return self.admin_chat_id is not None and user_id == self.admin_chat_id

    @staticmethod
    def build_help_text() -> str:
        from monika.interfaces.telegram.message_formatter import format_help_slip

        return format_help_slip(COMMAND_HELP)

    @staticmethod
    def build_confirm_keyboard(action_id: str) -> InlineKeyboardMarkup:
        """Create inline keyboard for AI action proposal confirmation (3-Tier Session Gate)."""
        return InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton("[OK] Allow Once", callback_data=f"confirm:{action_id}"),
                    InlineKeyboardButton("[PROSES] Allow for Session (4h)", callback_data=f"allow_session:{action_id}"),
                ],
                [
                    InlineKeyboardButton("[GAGAL] Deny", callback_data=f"reject:{action_id}"),
                ],
            ]
        )

    @staticmethod
    def build_trade_proposal_keyboard(analysis_id: Any) -> InlineKeyboardMarkup:
        """Create clean inline keyboard with Approve and Reject buttons for trade proposals."""
        return InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton("Approve (Execute)", callback_data=f"confirm:{analysis_id}"),
                    InlineKeyboardButton("Reject (Skip)", callback_data=f"reject:{analysis_id}"),
                ]
            ]
        )

    @staticmethod
    def build_close_keyboard(ticket: int, volume: Optional[float] = None) -> InlineKeyboardMarkup:
        """Create inline keyboard for position closure confirmation."""
        cb_data = f"close:{ticket}:{volume}" if volume is not None else f"close:{ticket}"
        btn_text = f"[ CLOSE #{ticket} ({volume} lot) ]" if volume is not None else f"[ CLOSE #{ticket} ]"
        return InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton(btn_text, callback_data=cb_data),
                    InlineKeyboardButton("[ CANCEL ]", callback_data="cancel"),
                ]
            ]
        )


__all__ = [
    "COMMAND_HELP",
    "COMMAND_REGISTRY",
    "CommandRegistry",
    "CommandRouter",
    "CommandSpec",
    "CommandType",
    "DEFAULT_COMMAND_SPECS",
    "DIRECT_COMMANDS",
]
