# ==============================================================================
# File: cli/subcommands/strategy.py
# Monika Quant Strategy & Profile Selector CLI Subcommand
# ==============================================================================

"""
CLI Subcommand for inspecting and switching multi-asset quantitative strategy profiles
and toggling individual EdgeStrategy modules without altering paper/live execution mode.
"""

from __future__ import annotations

import argparse
import asyncio
from pathlib import Path
from typing import Any

from rich.table import Table

from monika.core.config.strategy_profiles import DEFAULT_AI_ENGINE
from monika.interfaces.cli.subcommands.base import Subcommand
from monika.interfaces.cli.theme import get_console, get_ledger_box


class StrategySubcommand(Subcommand):
    """Manage multi-asset quantitative strategy profiles and individual strategy toggles."""

    name: str = "strategy"
    description: str = "List, select strategy profiles (penta_multi_asset), and enable or disable strategies."

    def register_subparser(self, subparsers: argparse._SubParsersAction) -> argparse.ArgumentParser:
        parser = subparsers.add_parser(self.name, help=self.description)
        act_sub = parser.add_subparsers(dest="strategy_action")

        list_p = act_sub.add_parser("list", help="Show active profile, available profiles, and strategy statuses.")
        list_p.add_argument("--config", type=str, default=None, help="Optional custom settings.yaml path")

        prof_p = act_sub.add_parser(
            "profile",
            help="Switch active strategy profile (penta_multi_asset or certified custom profile).",
        )
        prof_p.add_argument("profile_id", help="Profile ID or alias (e.g. penta_multi_asset, default, penta, core)")
        prof_p.add_argument(
            "--decision-mode",
            choices=["quant_profile", "hybrid", "ai_only"],
            default=None,
            help="Optional decision_mode override (defaults to profile specification)",
        )
        prof_p.add_argument(
            "--max-risk-usd",
            type=str,
            default=None,
            help="Optional max_risk_amount_usd override (number >= 10 or 'null' to uncap)",
        )
        prof_p.add_argument("--config", type=str, default=None, help="Optional custom settings.yaml path")

        en_p = act_sub.add_parser("enable", help="Enable a specific strategy inside trading.edge_strategy.strategies.")
        en_p.add_argument(
            "strategy_id", help="Strategy ID (e.g. connors_rsi2_equity, asia_brk_metals, metals_donchian_trend)"
        )
        en_p.add_argument("--config", type=str, default=None, help="Optional custom settings.yaml path")

        dis_p = act_sub.add_parser(
            "disable", help="Disable a specific strategy inside trading.edge_strategy.strategies."
        )
        dis_p.add_argument("strategy_id", help="Strategy ID")
        dis_p.add_argument("--config", type=str, default=None, help="Optional custom settings.yaml path")

        rb_p = act_sub.add_parser("rollback", help="Roll back to previous_strategy_profile with hot-reload.")
        rb_p.add_argument("--config", type=str, default=None, help="Optional custom settings.yaml path")

        return parser

    async def execute(self, args: argparse.Namespace) -> int:
        from monika.core.config.strategy_profiles import StrategyProfileService
        from monika.core.config.settings import load_settings
        from monika.interfaces.cli.context import silence_cli_console_logs

        silence_cli_console_logs()
        console = get_console()
        action = getattr(args, "strategy_action", "list") or "list"
        cfg_path_arg = getattr(args, "config", None)

        if action == "list":
            settings = load_settings(cfg_path_arg) if cfg_path_arg else load_settings()
            trading_cfg = (settings.get("trading") or {}) if isinstance(settings, dict) else {}
            risk_cfg = (trading_cfg.get("risk") or {}) if isinstance(trading_cfg, dict) else {}
            strats_cfg = ((trading_cfg.get("edge_strategy") or {}) if isinstance(trading_cfg, dict) else {}).get(
                "strategies", {}
            )
            from monika.core.config.trading_mode import resolve_trading_mode

            active_profile = str(trading_cfg.get("strategy_profile") or "penta_multi_asset")
            decision_mode = str(trading_cfg.get("decision_mode") or "hybrid")
            ai_engine = str(trading_cfg.get("ai_engine") or DEFAULT_AI_ENGINE)
            is_paper = resolve_trading_mode(settings).is_paper

            console.print(
                f"\n[bold]Active Profile:[/bold] [cyan]{active_profile}[/cyan]  |  "
                f"[bold]Decision Mode:[/bold] [yellow]{decision_mode}[/yellow]  |  "
                f"[bold]AI Engine:[/bold] [magenta]{ai_engine}[/magenta]  |  "
                f"[bold]Paper Mode:[/bold] [green]{is_paper}[/green]  |  "
                f"[bold]Risk/Trade:[/bold] {risk_cfg.get('risk_percent_per_trade', 1.25)}%  |  "
                f"[bold]Max Risk USD:[/bold] {risk_cfg.get('max_risk_amount_usd', 'None')}\n"
            )

            table = Table(title="Selectable Quantitative Strategy Profiles", show_header=True, box=get_ledger_box())
            table.add_column("Active", justify="center", no_wrap=True)
            table.add_column("Profile ID", style="cyan", no_wrap=True)
            table.add_column("Mode", style="yellow", no_wrap=True)
            table.add_column("AI Engine", style="magenta", no_wrap=True)
            table.add_column("Trades/Yr", justify="right", no_wrap=True)
            table.add_column("Win Rate", justify="right", no_wrap=True)
            table.add_column("CAGR", justify="right", no_wrap=True)
            table.add_column("Max DD", justify="right", no_wrap=True)

            for prof in StrategyProfileService.list_profiles():
                mark = "[green]*[/green]" if prof.profile_id == active_profile else ""
                table.add_row(
                    mark,
                    prof.profile_id,
                    prof.decision_mode,
                    str(getattr(prof, "ai_engine", DEFAULT_AI_ENGINE)),
                    prof.expected_trades_per_year,
                    prof.expected_win_rate_pct,
                    prof.expected_cagr_pct,
                    prof.expected_max_dd_pct,
                )
            console.print(table)

            if isinstance(strats_cfg, dict) and strats_cfg:
                s_table = Table(title="Configured Strategy Modules", show_header=True, box=get_ledger_box())
                s_table.add_column("Strategy ID", style="cyan")
                s_table.add_column("Enabled", justify="center")
                s_table.add_column("Parameters")
                for sid, scfg in sorted(strats_cfg.items()):
                    if isinstance(scfg, dict):
                        enabled = bool(scfg.get("enabled", True))
                        params_str = ", ".join(f"{k}={v}" for k, v in scfg.items() if k != "enabled")
                        s_table.add_row(sid, "[green]YES[/green]" if enabled else "[red]NO[/red]", params_str or "-")
                console.print(s_table)
            return 0

        if action == "profile":
            profile_id = str(getattr(args, "profile_id", "") or "").strip()
            decision_mode_override = getattr(args, "decision_mode", None)
            raw_max_usd = getattr(args, "max_risk_usd", None)

            kwargs: dict[str, Any] = {
                "decision_mode_override": decision_mode_override,
                "preserve_paper_trading": True,
                "target_path": Path(cfg_path_arg) if cfg_path_arg else None,
            }
            if raw_max_usd is not None:
                import math

                clean_usd = str(raw_max_usd).strip().lower()
                if clean_usd in ("none", "null", "uncap"):
                    kwargs["max_risk_amount_usd_override"] = None
                else:
                    try:
                        parsed_usd = float(clean_usd)
                    except ValueError:
                        console.print(f"[red]Invalid --max-risk-usd value: {raw_max_usd}[/red]")
                        return 2
                    if not math.isfinite(parsed_usd) or parsed_usd < 10.0:
                        console.print("[red]--max-risk-usd must be a finite number >= 10.0 or 'null'[/red]")
                        return 2
                    kwargs["max_risk_amount_usd_override"] = parsed_usd

            try:
                spec = StrategyProfileService.get_profile(profile_id)
                written = StrategyProfileService.apply_profile(profile_id, **kwargs)
            except Exception as exc:
                console.print(f"[red]Failed applying profile '{profile_id}': {exc}[/red]")
                return 1

            eff_mode = decision_mode_override or spec.decision_mode
            console.print(
                f"[green]Applied profile '[cyan]{spec.profile_id}[/cyan]' (decision_mode={eff_mode}) -> {written} "
                f"(paper_trading.enabled preserved)[/green]"
            )
            return 0

        if action in ("enable", "disable"):
            import copy
            import yaml

            from monika.core.config.atomic_writer import AtomicConfigWriter
            from monika.core.config.config_manager import ConfigManager
            from monika.core.config.schemas import TradingAgentConfig
            from monika.core.config.settings import resolve_config_path

            sid = str(getattr(args, "strategy_id", "") or "").strip()
            if not sid:
                console.print("[red]Strategy ID is required.[/red]")
                return 2
            enable_flag = action == "enable"
            target_path = Path(cfg_path_arg) if cfg_path_arg else Path(resolve_config_path())

            def _read_existing_yaml(path: Path) -> dict[str, Any]:
                if path.exists():
                    with open(path, encoding="utf-8") as fh:
                        loaded = yaml.safe_load(fh)
                        if isinstance(loaded, dict):
                            return loaded
                return {}

            existing = await asyncio.to_thread(_read_existing_yaml, target_path)

            merged = copy.deepcopy(existing)
            trading = merged.setdefault("trading", {})
            edge = trading.setdefault("edge_strategy", {})
            strats = edge.setdefault("strategies", {})
            cur_strat = dict(strats.get(sid) or {})
            cur_strat["enabled"] = enable_flag
            strats[sid] = cur_strat

            try:
                TradingAgentConfig.model_validate(merged)
                written = AtomicConfigWriter.update_in_place(
                    target_path,
                    {"trading": {"edge_strategy": {"strategies": {sid: {"enabled": enable_flag}}}}},
                )
                ConfigManager.get_instance().check_for_updates()
            except Exception as exc:
                console.print(f"[red]Failed toggling strategy '{sid}': {exc}[/red]")
                return 1

            state_word = "ENABLED" if enable_flag else "DISABLED"
            console.print(f"[green]Strategy '[cyan]{sid}[/cyan]' {state_word} -> {written}[/green]")
            return 0

        if action == "rollback":
            from monika.interfaces.cli.missions_cmd import run_profile_rollback

            try:
                prev_pid, written, reloaded = await run_profile_rollback(
                    target_path=Path(cfg_path_arg) if cfg_path_arg else None
                )
            except Exception as exc:
                console.print(f"[red]Failed rolling back strategy profile: {exc}[/red]")
                return 1
            console.print(
                f"[green]Rolled back strategy profile to '[cyan]{prev_pid}[/cyan]' -> {written} "
                f"(reloaded={reloaded})[/green]"
            )
            return 0

        console.print(f"[yellow]Unknown strategy action: {action}[/yellow]")
        return 2
