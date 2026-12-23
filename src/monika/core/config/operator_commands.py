# ==============================================================================
# File: core/config/operator_commands.py
# Description: Single Source of Truth (SSOT) for Telegram & CLI Operator Commands
# ==============================================================================

"""
Canonical Single Source of Truth for Monika operator commands across Telegram
and CLI surfaces. Consumed by Telegram CommandRegistry, prompt directives,
and the `list_operator_commands` introspection tool.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any, Optional

from monika.core.config._operator_surfaces import (
    DASHBOARD_PANEL_SPECS,
    REST_API_SURFACE_SPECS,
    DashboardPanelSpec,
    RestApiSurfaceSpec,
)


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


@dataclass(frozen=True)
class CliCommandSpec:
    """Single Source of Truth metadata for one Monika CLI subcommand."""

    name: str
    description: str
    category: str = "ops"
    admin_only: bool = False
    subcommands: tuple[str, ...] = ()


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
        "strategies",
        "_cmd_strategies",
        "[Strategi] Daftar profil, dual-track budget hybrid, & 8 sleeve HF9 aktif (Core + Playbooks)",
    ),
    CommandSpec(
        "profile",
        "_cmd_profile",
        "[Admin] Pilih/rollback profil strategi quant (mode hybrid preserved otomatis): /profile [penta_multi_asset|hyper_fortress_9|rollback] [hybrid|quant_profile|ai_only]",
        admin_only=True,
        command_type=CommandType.ADMIN,
    ),
    CommandSpec(
        "missions",
        "_cmd_missions",
        "[Admin] Pantau & kendalikan misi otonom (/missions, /mission status|steer|pause|resume|extend|cancel <id>)",
        aliases=("mission",),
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
        "[Model] Manajemen model & routing role: /model [list|show|add|edit|remove|sync|test|set|reset]",
        admin_only=True,
        command_type=CommandType.ADMIN,
    ),
    CommandSpec(
        "provider",
        "_cmd_provider",
        "[Provider] Manajemen provider, router & harness LLM: /provider [list|add|edit|remove|test]",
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


CLI_COMMAND_SPECS: tuple[CliCommandSpec, ...] = (
    CliCommandSpec("run", "Start the trading agent daemon", category="daemon", admin_only=True),
    CliCommandSpec("status", "Show system status, flags, and open positions", category="ops"),
    CliCommandSpec("pause", "Pause all new trading proposals", category="risk", admin_only=True),
    CliCommandSpec("resume", "Resume trading (clears pause flags)", category="risk", admin_only=True),
    CliCommandSpec("kill", "Trigger emergency kill switch", category="risk", admin_only=True),
    CliCommandSpec("stop", "Stop the background trading daemon gracefully", category="daemon", admin_only=True),
    CliCommandSpec("positions", "List all open positions (real & paper)", category="trading"),
    CliCommandSpec("unsuspend", "Unsuspend symbols blocked by streak losses", category="risk", admin_only=True),
    CliCommandSpec("tui", "Launch rich Textual terminal dashboard", category="interface"),
    CliCommandSpec("chat", "Interactive REPL chat with agent", category="interface"),
    CliCommandSpec(
        "config",
        "Inspect and update system configuration",
        category="config",
        admin_only=True,
        subcommands=("show", "set", "get", "unset", "edit"),
    ),
    CliCommandSpec("onboarding", "Launch trader personalization and risk style onboarding interview", category="setup"),
    CliCommandSpec("sessions", "List conversation sessions with metadata", category="interface"),
    CliCommandSpec("logs", "Stream activity logs", category="diagnostics"),
    CliCommandSpec("doctor", "Run comprehensive system diagnostics (CLI only, not Telegram)", category="diagnostics"),
    CliCommandSpec("completion", "Generate shell completion script", category="ops"),
    CliCommandSpec("setup", "Launch interactive onboarding setup wizard", category="setup"),
    CliCommandSpec(
        "profile",
        "Manage isolated trading environments and profiles",
        category="config",
        subcommands=("list", "use", "create", "delete", "export", "import"),
    ),
    CliCommandSpec("ask", "Send a single question or command to Monika chat agent", category="interface"),
    CliCommandSpec("analyze", "Trigger ad-hoc multi-timeframe analysis for a symbol", category="trading"),
    CliCommandSpec("backtest", "Run historical backtest or walk-forward analysis", category="analytics"),
    CliCommandSpec("mcp", "Start or inspect Model Context Protocol server", category="ops"),
    CliCommandSpec(
        "plugin",
        "Manage plugins: list, install, uninstall, info, enable, disable",
        category="ops",
        subcommands=("list", "install", "uninstall", "info", "enable", "disable"),
    ),
    CliCommandSpec(
        "benchmark",
        "Evaluate LLM models, test tiers, and inspect leaderboards",
        category="analytics",
        subcommands=("run", "leaderboard", "history", "tasks", "models"),
    ),
    CliCommandSpec(
        "eval",
        "Run offline evaluations and point-in-time LLM decision replay",
        category="analytics",
        subcommands=("replay",),
    ),
    CliCommandSpec("stress-test", "Run adversarial hostile market probe battery", category="diagnostics"),
    CliCommandSpec("backup", "Create database backup snapshot", category="ops", admin_only=True),
    CliCommandSpec(
        "auth",
        "Manage subscription and OAuth authentication",
        category="setup",
        subcommands=("status", "login", "logout"),
    ),
    CliCommandSpec("harness-audit", "Run hermetic agent-harness invariant audit", category="diagnostics"),
    CliCommandSpec("acp", "Run Agent Client Protocol stdio JSON-RPC 2.0 bridge", category="ops"),
    CliCommandSpec("upgrade", "Upgrade installation from Trial Package to Full Package", category="setup"),
    CliCommandSpec(
        "daemon",
        "Manage Monika Trading Agent daemon process lifecycle",
        category="daemon",
        admin_only=True,
        subcommands=("status", "pause", "resume", "kill", "stop"),
    ),
    CliCommandSpec(
        "trading",
        "Trading operations and position inspection",
        category="trading",
        subcommands=("positions", "unsuspend"),
    ),
    CliCommandSpec(
        "simulation",
        "Run backtests and parallel market scenario stress-tests",
        category="analytics",
        subcommands=("backtest", "scenario"),
    ),
    CliCommandSpec(
        "runcard",
        "Generate and verify cryptographic execution run cards",
        category="diagnostics",
        subcommands=("generate", "verify"),
    ),
    CliCommandSpec(
        "desks",
        "Inspect declarative institutional trading desk swarms",
        category="analytics",
        subcommands=("list", "inspect"),
    ),
    CliCommandSpec(
        "strategy",
        "Select or roll back strategy profiles and enable or disable strategies",
        category="trading",
        subcommands=("list", "profile", "rollback", "enable", "disable"),
    ),
    CliCommandSpec(
        "missions",
        "Inspect, steer, extend, and cancel autonomous missions",
        category="ops",
        admin_only=True,
        subcommands=("list", "status", "steer", "extend", "cancel"),
    ),
    CliCommandSpec(
        "models",
        "Manage unified AI model catalog (list, show, add, edit, remove, sync, test, assign)",
        category="config",
        admin_only=True,
        subcommands=("list", "show", "add", "edit", "remove", "sync", "test", "assign"),
    ),
    CliCommandSpec(
        "providers",
        "Manage dynamic AI providers, routers, and harnesses (list, add, edit, remove, test)",
        category="config",
        admin_only=True,
        subcommands=("list", "add", "edit", "remove", "test"),
    ),
)


_QUICK_COMMAND_USAGE: tuple[tuple[str, str], ...] = (
    ("status", "/status"),
    ("positions", "/positions"),
    ("risk", "/risk"),
    ("chart", "/chart [sym] [tf]"),
    ("smc", "/smc [sym] [tf]"),
    ("calendar", "/calendar [ccy]"),
    ("macro_weekly", "/macro_weekly [days]"),
    ("brief", "/brief"),
    ("report", "/report"),
    ("tearsheet", "/tearsheet [days]"),
    ("research", "/research [topic]"),
    ("reset", "/reset"),
    ("help", "/help"),
)


def format_quick_operator_commands() -> str:
    """Format verified Telegram quick-command reference derived strictly from DEFAULT_COMMAND_SPECS."""
    registered = {spec.name for spec in DEFAULT_COMMAND_SPECS}
    items = [f"`{usage}`" for name, usage in _QUICK_COMMAND_USAGE if name in registered]
    return ", ".join(items)


def catalog_for_operator(
    *,
    is_admin: bool = False,
    surface: str = "all",
    query: Optional[str] = None,
) -> dict[str, Any]:
    """Return RBAC-filtered Telegram, CLI, Dashboard, and REST API surface specs from SSOT."""
    norm_surface = (surface or "all").strip().lower()
    if norm_surface not in ("all", "telegram", "cli", "dashboard", "api"):
        norm_surface = "all"
    q_low = str(query or "").strip().lower()

    def _matches(text_parts: tuple[str, ...]) -> bool:
        if not q_low:
            return True
        hay = " ".join(p for p in text_parts if p).lower()
        return all(tok in hay for tok in q_low.split())

    tg_items: list[dict[str, Any]] = []
    if norm_surface in ("all", "telegram"):
        for spec in DEFAULT_COMMAND_SPECS:
            if spec.admin_only and not is_admin:
                continue
            if not _matches((spec.name, *spec.aliases, spec.help_text, spec.menu_description)):
                continue
            tg_items.append(
                {
                    "command": f"/{spec.name}",
                    "name": spec.name,
                    "aliases": [f"/{a}" for a in spec.aliases],
                    "type": spec.command_type.value,
                    "admin_only": spec.admin_only,
                    "description": spec.help_text or spec.menu_description or f"/{spec.name}",
                }
            )

    cli_items: list[dict[str, Any]] = []
    if norm_surface in ("all", "cli"):
        for cli_spec in CLI_COMMAND_SPECS:
            if cli_spec.admin_only and not is_admin:
                continue
            if not _matches((cli_spec.name, cli_spec.category, cli_spec.description, *cli_spec.subcommands)):
                continue
            cli_items.append(
                {
                    "command": f"monika {cli_spec.name}",
                    "name": cli_spec.name,
                    "category": cli_spec.category,
                    "admin_only": cli_spec.admin_only,
                    "subcommands": list(cli_spec.subcommands),
                    "description": cli_spec.description,
                }
            )

    dashboard_items: list[dict[str, Any]] = []
    if norm_surface in ("all", "dashboard"):
        for panel in DASHBOARD_PANEL_SPECS:
            if panel.admin_only and not is_admin:
                continue
            if not _matches((panel.tab_id, panel.workspace_id, panel.workspace_label, panel.label, panel.description)):
                continue
            dashboard_items.append(
                {
                    "tab_id": panel.tab_id,
                    "workspace": f"{panel.workspace_roman}. {panel.workspace_label}",
                    "workspace_id": panel.workspace_id,
                    "label": panel.label,
                    "admin_only": panel.admin_only,
                    "description": panel.description,
                }
            )

    api_items: list[dict[str, Any]] = []
    if norm_surface in ("all", "api"):
        for api_spec in REST_API_SURFACE_SPECS:
            if api_spec.admin_only and not is_admin:
                continue
            if not _matches(
                (
                    api_spec.prefix,
                    api_spec.surface_name,
                    api_spec.policy_class,
                    api_spec.description,
                    *api_spec.endpoints,
                )
            ):
                continue
            api_items.append(
                {
                    "prefix": api_spec.prefix,
                    "surface": api_spec.surface_name,
                    "policy_class": api_spec.policy_class,
                    "admin_only": api_spec.admin_only,
                    "endpoints": list(api_spec.endpoints),
                    "description": api_spec.description,
                }
            )

    return {
        "status": "success",
        "surface": norm_surface,
        "is_admin": bool(is_admin),
        "telegram_count": len(tg_items),
        "cli_count": len(cli_items),
        "dashboard_count": len(dashboard_items),
        "api_count": len(api_items),
        "telegram_commands": tg_items,
        "cli_commands": cli_items,
        "dashboard_panels": dashboard_items,
        "api_surfaces": api_items,
    }


__all__ = [
    "CLI_COMMAND_SPECS",
    "CliCommandSpec",
    "CommandSpec",
    "CommandType",
    "DASHBOARD_PANEL_SPECS",
    "DEFAULT_COMMAND_SPECS",
    "DashboardPanelSpec",
    "REST_API_SURFACE_SPECS",
    "RestApiSurfaceSpec",
    "catalog_for_operator",
    "format_quick_operator_commands",
]
