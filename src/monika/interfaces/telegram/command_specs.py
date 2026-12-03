"""
SSOT CommandSpec Definitions & CommandType Enum for Telegram Bot.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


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
        "[Positions] Daftar posisi MT5 yang sedang terbuka",
        menu_description="Daftar posisi MT5 terbuka",
    ),
    CommandSpec("brief", "_cmd_brief", "[Brief] Ringkasan fundamental terkini dari analisis AI"),
    CommandSpec("analysis", "_cmd_analysis", "[Analisis] Analisis terkini untuk simbol: /analysis <symbol>"),
    CommandSpec("pipeline", "_cmd_pipeline", "[Pipeline] Ringkasan alur graf DAG LangGraph dan status node pipeline"),
    CommandSpec("history", "_cmd_history", "[Riwayat] 10 aktivitas terakhir"),
    CommandSpec(
        "risk",
        "_cmd_risk",
        "[Risk] Status limit risiko dan drawdown saat ini",
        menu_description="Status risiko & drawdown",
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
        "[Admin] Arsipkan item intelijen pasar: /archive_intel <id>",
        admin_only=True,
        command_type=CommandType.ADMIN,
    ),
    CommandSpec("regime", "_cmd_regime", "[Rezim] Deteksi rezim makro dan volatilitas terkini"),
    CommandSpec("audit", "_cmd_audit", "[Audit] Jejak audit penalaran trade: /audit <ticket>"),
    CommandSpec(
        "pause",
        "_cmd_pause",
        "[Admin] Jeda eksekusi trading: /pause [durasi] [alasan]",
        admin_only=True,
        command_type=CommandType.ADMIN,
    ),
    CommandSpec(
        "resume", "_cmd_resume", "[Admin] Resume eksekusi trading", admin_only=True, command_type=CommandType.ADMIN
    ),
    CommandSpec(
        "suspend",
        "_cmd_suspend",
        "[Admin] Suspend trading simbol tertentu: /suspend <symbol> [durasi] [alasan]",
        admin_only=True,
        command_type=CommandType.ADMIN,
    ),
    CommandSpec(
        "unsuspend",
        "_cmd_unsuspend",
        "[Admin] Buka blokir suspensi simbol: /unsuspend <symbol|all>",
        admin_only=True,
        command_type=CommandType.ADMIN,
    ),
    CommandSpec(
        "kill",
        "_cmd_kill",
        "[Admin] Emergency kill switch — close all positions (with confirmation)",
        admin_only=True,
        command_type=CommandType.ADMIN,
        bypass_guards=True,
    ),
    CommandSpec(
        "emergency",
        "_cmd_emergency",
        "[Admin] Immediate kill switch — force-close all positions WITHOUT confirmation",
        admin_only=True,
        command_type=CommandType.ADMIN,
        bypass_guards=True,
    ),
    CommandSpec(
        "close",
        "_cmd_close",
        "[Admin] Close specific position: /close <ticket> [volume]",
        admin_only=True,
        command_type=CommandType.ADMIN,
    ),
    CommandSpec(
        "closeall",
        "_cmd_closeall",
        "[Admin] Close all open positions (with confirmation)",
        admin_only=True,
        command_type=CommandType.ADMIN,
        bypass_guards=True,
    ),
    CommandSpec(
        "override",
        "_cmd_override",
        "[Admin] Override dynamic risk parameters: /override <param> <val>",
        admin_only=True,
        command_type=CommandType.ADMIN,
    ),
    CommandSpec(
        "run", "_cmd_run", "[Admin] Paksa eksekusi siklus analisis", admin_only=True, command_type=CommandType.ADMIN
    ),
    CommandSpec(
        "backtest",
        "_cmd_backtest",
        "[Backtest] Jalankan backtest historis: /backtest [simbol] [hari]",
        admin_only=True,
        command_type=CommandType.ADMIN,
    ),
    CommandSpec(
        "approvals",
        "_cmd_approvals",
        "[Approvals] Daftar antrean tindakan pending yang butuh persetujuan",
        admin_only=True,
        command_type=CommandType.ADMIN,
    ),
    CommandSpec(
        "approve",
        "_cmd_approve",
        "[Approve] Setujui tindakan pending: /approve <action_id>",
        admin_only=True,
        command_type=CommandType.ADMIN,
    ),
    CommandSpec(
        "reject",
        "_cmd_reject",
        "[Reject] Tolak tindakan pending: /reject <action_id>",
        admin_only=True,
        command_type=CommandType.ADMIN,
    ),
    CommandSpec(
        "steer",
        "_cmd_steer",
        "[Steer] Suntikkan instruksi taktis ke siklus analisis: /steer <symbol> <msg>",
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
        "[Reset] Bersihkan riwayat chat dan reset memori sesi obrolan: /reset (alias: /new)",
        command_type=CommandType.ADMIN,
        aliases=("clear_session", "new"),
        menu_description="Reset / mulai ulang sesi obrolan",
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
