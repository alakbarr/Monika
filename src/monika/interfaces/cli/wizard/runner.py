"""
SetupWizard Orchestrator & Atomic Persistence Runner.
"""

from __future__ import annotations

import logging
import os
import sys
from typing import Any, Dict, Optional

from rich.prompt import Prompt

from monika.interfaces.cli.wizard.probes import (
    clean_terminal_input,
    detect_9router_status,
    detect_mt5_path,
    get_missing_setup_items,
    test_db_connection,
    test_llm_connection,
    test_mt5_connection,
)
from monika.interfaces.cli.wizard.steps_broker_db import step_broker, step_db
from monika.interfaces.cli.wizard.steps_llm_risk import step_llm, step_risk
from monika.interfaces.cli.wizard.steps_paper_telegram import step_paper, step_telegram

logger = logging.getLogger("TradingAgent.CLI.SetupWizard")


class SetupWizard:
    """Guided terminal configuration wizard with live broker handshake and atomic persistence."""

    def __init__(self, settings_path: Optional[str] = None):
        if settings_path is None:
            from monika.core.config.settings import resolve_config_path

            settings_path = resolve_config_path()
        self.settings_path = settings_path

    @staticmethod
    def detect_mt5_path() -> Optional[str]:
        return detect_mt5_path()

    @staticmethod
    def detect_9router_status() -> Dict[str, Any]:
        return detect_9router_status()

    @staticmethod
    def get_missing_setup_items() -> Dict[str, bool]:
        return get_missing_setup_items()

    def _test_mt5_connection(self, account: str, password: str, server: str, path: str) -> bool:
        return test_mt5_connection(account, password, server, path)

    def _test_db_connection(self, db_url: str) -> bool:
        return test_db_connection(db_url)

    def _test_llm_connection(self, provider: str, api_key: str) -> bool:
        return test_llm_connection(provider, api_key)

    def run_wizard(self, section: str = "all", quick: bool = False) -> bool:
        from monika.core.config.atomic_writer import AtomicConfigWriter
        from monika.core.config.env_file_manager import EnvFileManager
        from monika.core.config.settings import get_installation_tier
        from monika.core.paths import get_repo_root
        from monika.interfaces.cli.theme import (
            BRASS,
            MUTED,
            PHOSPHOR_AMBER,
            get_console,
            stamp_err,
            stamp_info,
            stamp_ok,
            stamp_warn,
        )

        console = get_console()
        console.print(f"\n[{PHOSPHOR_AMBER}]══════════════════════════════════════════════════════════════[/]")
        console.print(f"[{PHOSPHOR_AMBER}]       MONIKA (MT5 TRADING AGENT) — SETUP WIZARD             [/]")
        console.print(f"[{PHOSPHOR_AMBER}]══════════════════════════════════════════════════════════════[/]\n")

        if not sys.stdin or not hasattr(sys.stdin, "isatty") or not sys.stdin.isatty():
            console.print(
                f"{stamp_warn('HEADLESS')} Non-interactive environment detected. Use `monika config set` or environment variables."
            )
            return False

        env_updates: Dict[str, str] = {}
        settings_updates: Dict[str, Any] = {}

        missing_items = self.get_missing_setup_items()
        if quick:
            console.print(f"{stamp_info('QUICK')} Quick mode: checking unconfigured items...")
            for k, is_missing in missing_items.items():
                status_icon = stamp_warn("MISSING") if is_missing else stamp_ok("CONFIGURED")
                console.print(f"  {status_icon} Component {k.upper()}")

        def _ask_step(prompt_text: str, default: str = "", password: bool = False) -> str:
            if password and default:
                suffix = default[-4:] if len(default) > 4 else ""
                hint = f" (configured: ****{suffix}; press Enter to keep)"
                val = Prompt.ask(f"{prompt_text}{hint}", default="", password=True, show_default=False)
                cleaned = clean_terminal_input(val)
                return cleaned if cleaned else default
            val = Prompt.ask(prompt_text, default=default, password=password, show_default=not password)
            return clean_terminal_input(val)

        installed_tier = "trial"
        if section == "all":
            console.print(f"[bold {BRASS}]Select Installation Package Tier:[/]")
            console.print("  1. [bold green]Trial Package (Quick Start - Recommended)[/]")
            console.print("     • 100% Paper Trading Sandbox (zero financial risk)")
            console.print("     • Zero-Config SQLite Database (ready immediately, no DB install)")
            console.print("     • Google Gemini Free Tier (with multi-key rotation guidance)")
            console.print("     • CLI Control + optional Telegram oversight\n")
            console.print(f"  2. [bold {BRASS}]Full Package (All Advanced Features)[/]")
            console.print("     • PostgreSQL 16+ Database (production multi-process & live trading)")
            console.print("     • Full Web Dashboard (React 19 / Vite telemetry)")
            console.print("     • 9Router AI Gateway & multi-provider LLM rotation")
            console.print("     • TimesFM 3.0 neural volatility forecasting")
            console.print("     • Native or VPS Wine MetaTrader 5 broker connectivity\n")

            tier_sel = _ask_step("Choose Package [1=Trial (Recommended) / 2=Full]", default="1")
            installed_tier = "full" if tier_sel == "2" else "trial"
            settings_updates["installation_tier"] = installed_tier
            console.print(
                f"  {stamp_ok('PACKAGE SELECTED')} [bold {BRASS}]{installed_tier.upper()}[/] package configuration active.\n"
            )
        else:
            installed_tier = get_installation_tier(self.settings_path)

        current_step = 1
        max_step = 6
        while 1 <= current_step <= max_step:
            if current_step == 1:
                current_step, _ = step_broker(
                    section=section,
                    current_step=current_step,
                    env_updates=env_updates,
                    settings_updates=settings_updates,
                    ask_step=_ask_step,
                )
            elif current_step == 2:
                current_step, _ = step_db(
                    section=section,
                    installed_tier=installed_tier,
                    current_step=current_step,
                    env_updates=env_updates,
                    ask_step=_ask_step,
                )
            elif current_step == 3:
                current_step, _ = step_llm(
                    section=section,
                    installed_tier=installed_tier,
                    current_step=current_step,
                    env_updates=env_updates,
                    settings_updates=settings_updates,
                    ask_step=_ask_step,
                )
            elif current_step == 4:
                current_step, _ = step_risk(
                    section=section,
                    current_step=current_step,
                    settings_updates=settings_updates,
                    ask_step=_ask_step,
                )
            elif current_step == 5:
                current_step, _ = step_paper(
                    section=section,
                    current_step=current_step,
                    settings_updates=settings_updates,
                    ask_step=_ask_step,
                )
            else:
                current_step, _ = step_telegram(
                    section=section,
                    installed_tier=installed_tier,
                    current_step=current_step,
                    env_updates=env_updates,
                    settings_updates=settings_updates,
                    ask_step=_ask_step,
                )

        console.print(f"\n[{PHOSPHOR_AMBER}]══════════════════════════════════════════════════════════════[/]")
        console.print(f"[{PHOSPHOR_AMBER}]              PRE-FLIGHT READINESS CHECKLIST                  [/]")
        console.print(f"[{PHOSPHOR_AMBER}]══════════════════════════════════════════════════════════════[/]\n")

        db_type = (
            "Zero-Config SQLite (WAL Mode)"
            if installed_tier == "trial" or "sqlite" in env_updates.get("DATABASE_URL", "")
            else "PostgreSQL 16+ Production"
        )
        llm_providers: list[str] = []
        seen_env_keys: set[str] = set()
        for env_key, label in (
            ("GEMINI_API_KEY", "Google Gemini"),
            ("OPENROUTER_API_KEY", "OpenRouter"),
            ("GROQ_API_KEY", "Groq"),
            ("ANTHROPIC_API_KEY", "Anthropic"),
            ("OPENAI_API_KEY", "OpenAI"),
        ):
            seen_env_keys.add(env_key)
            if env_updates.get(env_key) or os.environ.get(env_key):
                llm_providers.append(label)
        try:
            from monika.core.models.store import ModelCatalogStore

            for pspec in ModelCatalogStore.get_instance().get_snapshot().provider_index.values():
                if (
                    pspec.api_key_env
                    and pspec.api_key_env not in seen_env_keys
                    and (env_updates.get(pspec.api_key_env) or os.environ.get(pspec.api_key_env))
                ):
                    seen_env_keys.add(pspec.api_key_env)
                    llm_providers.append(pspec.display_name)
        except (OSError, ValueError, RuntimeError) as exc:
            import logging as _logging

            _logging.getLogger(__name__).debug("Optional UDMC wizard provider summary skipped: %s", exc)
        llm_display = ", ".join(llm_providers) if llm_providers else "None"

        console.print(
            f"  {stamp_ok('PACKAGE')}  Tier: [bold {BRASS}]{installed_tier.upper()}[/] | Execution: [bold green]Paper Trading Sandbox[/]"
        )
        console.print(f"  {stamp_ok('DATABASE')} Engine: [bold]{db_type}[/]")
        mt5_acc = env_updates.get("MT5_ACCOUNT") or os.environ.get("MT5_ACCOUNT", "Demo/Configured")
        console.print(
            f"  {stamp_ok('TERMINAL')} MetaTrader 5: Account [bold]{mt5_acc}[/] ({env_updates.get('MT5_SERVER', 'MetaQuotes-Demo')})"
        )
        console.print(f"  {stamp_ok('AI FABRIC')} Models: [bold]{llm_display}[/]")
        tele_id = env_updates.get("TELEGRAM_ADMIN_CHAT_ID") or os.environ.get(
            "TELEGRAM_ADMIN_CHAT_ID", "Optional/Skipped"
        )
        console.print(f"  {stamp_ok('TELEGRAM')} Oversight: Admin ID [bold]{tele_id}[/]")
        llm_upd = settings_updates.get("llm", {})
        prov_upd = llm_upd.get("providers", {}) if isinstance(llm_upd, dict) else {}
        nine_r_enabled = bool(
            (prov_upd.get("ninerouter") or prov_upd.get("9router") or llm_upd.get("nine_router") or {}).get("enabled")
        )
        nine_r_status = "Enabled (localhost:20128)" if nine_r_enabled else "Optional (Skipped)"
        console.print(f"  {stamp_info('9ROUTER')}  Gateway: [bold]{nine_r_status}[/]\n")

        console.print(f"{stamp_info('PERSIST')} Saving configuration and credentials securely...")
        if env_updates:
            target_env = EnvFileManager.get_active_env_path()
            try:
                env_ok = EnvFileManager.update_env_values(env_updates, env_path=target_env, allow_bootstrap_vars=True)
            except Exception as env_err:
                console.print(f"  {stamp_err('ENV ERROR')} Failed to save credentials: {env_err}")
                return False
            if env_ok:
                console.print(f"  {stamp_ok('ENV SAVED')} Credentials securely written to {target_env}.")
                for k, v in env_updates.items():
                    os.environ[k] = v
            else:
                console.print(f"  {stamp_err('ENV ERROR')} Failed to save credentials to .env file.")
                return False

        try:
            AtomicConfigWriter.update_in_place(self.settings_path, settings_updates)
            console.print(
                f"  {stamp_ok('CONFIG SAVED')} Settings updated in {self.settings_path} (comments preserved)."
            )
        except Exception as e:
            console.print(f"  {stamp_err('CONFIG ERROR')} Failed to update {self.settings_path}: {e}")
            return False

        try:
            tier_marker = os.path.join(str(get_repo_root()), ".monika_tier")
            with open(tier_marker, "w", encoding="utf-8") as f:
                f.write(installed_tier.strip().lower() + "\n")
        except Exception as exc:
            logger.debug("SetupWizard antigravity tier marker write skipped: %s", exc)

        console.print(f"\n[{PHOSPHOR_AMBER}]══════════════════════════════════════════════════════════════[/]")
        console.print(
            f"{stamp_ok('SETUP COMPLETED')} Monika successfully configured ({installed_tier.upper()} Package)!"
        )
        console.print(f"[{MUTED}]Next Recommended Steps:[/]")
        console.print(f"  1. System Diagnostics: [bold {BRASS}]python -m monika.interfaces.cli.main doctor[/]")
        console.print(f"  2. Trader Personality: [bold {BRASS}]python -m monika.interfaces.cli.main onboarding[/]")
        console.print(
            f"  3. Launch Monika:      [bold {BRASS}]python -m monika.interfaces.cli.main run[/] (or use the launcher)"
        )
        if installed_tier == "trial":
            console.print("  4. Upgrade to Full:    [bold cyan]python -m monika.interfaces.cli.main upgrade[/]")
        console.print(f"[{PHOSPHOR_AMBER}]══════════════════════════════════════════════════════════════[/]\n")
        return True
