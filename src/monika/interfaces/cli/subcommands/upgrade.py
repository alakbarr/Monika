# ==============================================================================
# File: cli/subcommands/upgrade.py
# ==============================================================================

"""
Subcommand: upgrade
Interactive, step-by-step upgrade from Monika Trial Package to Full Package.
Handles PostgreSQL transition, Web Dashboard compilation, 9Router, and TimesFM.
"""

import argparse
import asyncio
import os
import secrets
import shutil
import subprocess
import sys
from typing import Any, Dict, Optional

from rich.prompt import Confirm, Prompt
from rich.table import Table

from monika.core.config.atomic_writer import AtomicConfigWriter
from monika.core.config.settings import get_installation_tier, load_settings
from monika.core.config.env_file_manager import EnvFileManager
from monika.interfaces.cli.subcommands.base import Subcommand
from monika.interfaces.cli.theme import (
    BRASS,
    LEDGER_BOX,
    MUTED,
    PAPER,
    PHOSPHOR_AMBER,
    get_console,
    stamp_err,
    stamp_info,
    stamp_ok,
    stamp_warn,
)


class UpgradeSubcommand(Subcommand):
    """Handles migration and feature unlocking from Trial to Full package."""

    name: str = "upgrade"
    description: str = "Upgrade installation from Trial Package to Full Package"

    def register_subparser(self, subparsers: argparse._SubParsersAction) -> argparse.ArgumentParser:
        parser = subparsers.add_parser(
            self.name,
            help=self.description,
            description="Upgrade from Trial to Full package with automated DB migration and dependency setup.",
        )
        parser.add_argument(
            "--yes", "-y", action="store_true", default=False, help="Automatic non-interactive confirmation"
        )
        parser.add_argument(
            "--skip-npm", action="store_true", default=False, help="Skip dashboard npm dependencies installation"
        )
        parser.add_argument(
            "--skip-weights",
            action="store_true",
            default=False,
            help="Skip TimesFM neural forecasting weights download",
        )
        return parser

    async def execute(self, args: argparse.Namespace) -> int:
        from urllib.parse import urlparse
        from rich.markup import escape
        from monika.interfaces.cli.context import is_daemon_running

        console = get_console()
        if is_daemon_running():
            console.print(
                f"{stamp_err('DAEMON ACTIVE')} Monika trading daemon is currently running. "
                "Stop it first (`monika stop`) before upgrading."
            )
            return 1

        console.print(f"\n[{PHOSPHOR_AMBER}]══════════════════════════════════════════════════════════════[/]")
        console.print(f"[{PHOSPHOR_AMBER}]       MONIKA — UPGRADE TO FULL PACKAGE                      [/]")
        console.print(f"[{PHOSPHOR_AMBER}]══════════════════════════════════════════════════════════════[/]\n")

        settings = load_settings()
        curr_tier = get_installation_tier(settings)
        auto_yes = getattr(args, "yes", False)

        if curr_tier == "full":
            console.print(f"{stamp_ok('ALREADY FULL')} System is already configured in Full Package mode.")
            re_run = (
                True if auto_yes else Confirm.ask("Re-run upgrade checklist to verify all components?", default=False)
            )
            if not re_run:
                return 0

        # Display upgrade summary table
        tbl = Table(
            title=f"[{PHOSPHOR_AMBER}]Upgrade Components Overview[/]",
            box=LEDGER_BOX,
            header_style=f"bold {PHOSPHOR_AMBER}",
        )
        tbl.add_column("Component", style=f"bold {BRASS}")
        tbl.add_column("Trial Mode", style=MUTED)
        tbl.add_column("Full Package Target", style=PAPER)

        tbl.add_row("Database", "Zero-config SQLite", "PostgreSQL 16+ (multi-process)")
        tbl.add_row("Dashboard UI", "CLI + Telegram only", "React 19 / Vite Web Cockpit")
        tbl.add_row("AI Routing", "Direct Gemini Pool", "9Router Gateway + Multi-Provider")
        tbl.add_row("Forecasting", "ATR / ADR Indicators", "Google TimesFM 3.0 Neural Quantiles")
        tbl.add_row("Execution", "Paper Trading Sandbox", "Dual Engine (Paper + MT5 Live Bridge)")
        console.print(tbl)
        console.print()

        auto_yes = getattr(args, "yes", False)
        if not auto_yes:
            if not Confirm.ask("Proceed with upgrading Monika to Full Package?", default=True):
                console.print(f"\n[{MUTED}]Upgrade cancelled by operator.[/{MUTED}]\n")
                return 0

        env_updates: Dict[str, str] = {}
        settings_updates: Dict[str, Any] = {"installation_tier": "full"}
        from monika.core.paths import get_repo_root

        base_dir = str(get_repo_root())

        # ── 1. Database Upgrade: SQLite -> PostgreSQL ──
        console.print(f"\n{stamp_info('DATABASE')} [bold {BRASS}]Phase 1: PostgreSQL Configuration[/]")
        curr_db = os.environ.get("DATABASE_URL", "")
        if "postgresql" not in curr_db.lower():
            console.print(
                f"  [{MUTED}]Current DB is SQLite. Full Package requires PostgreSQL for concurrent processing.[/{MUTED}]"
            )
            generated_pg_password = secrets.token_urlsafe(24)
            default_pg = f"postgresql+asyncpg://postgres:{generated_pg_password}@localhost:5432/monika_trading"
            pg_url = (
                default_pg if auto_yes else Prompt.ask("PostgreSQL Connection URL (asyncpg format)", default=default_pg)
            )
            env_updates["DATABASE_URL"] = pg_url

            # Test connection
            from monika.interfaces.cli.wizard.runner import SetupWizard

            wizard = SetupWizard()
            pg_ok = await asyncio.to_thread(wizard._test_db_connection, pg_url)

            if not pg_ok:
                spawn_docker = (
                    True
                    if auto_yes
                    else Confirm.ask(
                        "PostgreSQL connection failed. Spawn local Docker PostgreSQL container (monika-postgres)?",
                        default=True,
                    )
                )
                if spawn_docker:
                    try:
                        console.print(f"  {stamp_info('DOCKER')} Spawning container monika-postgres...")
                        run_res = await asyncio.to_thread(
                            subprocess.run,
                            [
                                "docker",
                                "run",
                                "-d",
                                "--name",
                                "monika-postgres",
                                "-e",
                                f"POSTGRES_PASSWORD={generated_pg_password}",
                                "-e",
                                "POSTGRES_DB=monika_trading",
                                "-p",
                                "5432:5432",
                                "postgres:16-alpine",
                            ],
                            capture_output=True,
                            text=True,
                            timeout=30,
                        )
                        if run_res.returncode == 0:
                            console.print(f"  {stamp_ok('DOCKER')} PostgreSQL container active! Waiting 3s...")
                            await asyncio.sleep(3)
                            pg_ok = await asyncio.to_thread(wizard._test_db_connection, pg_url)
                        else:
                            err_txt = escape((run_res.stderr or run_res.stdout or "")[:200])
                            console.print(f"  {stamp_warn('DOCKER')} Docker error: {err_txt}")
                    except Exception as d_err:
                        console.print(f"  {stamp_warn('DOCKER')} Docker execution failed: {escape(str(d_err))}")

            run_mig = pg_ok or (
                True
                if auto_yes
                else Confirm.ask("Continue with database migration (alembic upgrade head)?", default=True)
            )
            if run_mig:
                migrated_via_engine = False
                try:
                    from monika.application.services.onboarding_wizard_service import OnboardingWizardService
                    from monika.core.paths import get_data_dir

                    trial_db = get_data_dir() / "monika.db"
                    if "sqlite" in curr_db.lower() or trial_db.is_file():
                        console.print(f"  {stamp_info('MIGRATION')} Running Trial-to-Full data migration...")
                        upg_res = await OnboardingWizardService.upgrade_trial_to_full(target_database_url=pg_url)
                        console.print(
                            f"  {stamp_ok('MIGRATION')} Migrated {upg_res['rows_migrated']} rows across "
                            f"{upg_res['tables_migrated']} tables (backup sha256={upg_res['backup_sha256'][:12]}...)."
                        )
                        migrated_via_engine = True
                except Exception as eng_err:
                    console.print(f"  {stamp_warn('MIGRATION')} Trial-to-Full engine note: {escape(str(eng_err))}")

                if not migrated_via_engine:
                    try:
                        console.print(f"  {stamp_info('ALEMBIC')} Running database migrations...")
                        mig_env = {**os.environ, "DATABASE_URL": pg_url}
                        m_res = await asyncio.to_thread(
                            subprocess.run,
                            [sys.executable, "-m", "alembic", "upgrade", "head"],
                            cwd=base_dir,
                            env=mig_env,
                            capture_output=True,
                            text=True,
                            timeout=60,
                        )
                        if m_res.returncode == 0:
                            console.print(
                                f"  {stamp_ok('MIGRATION')} PostgreSQL schema initialized to latest revision."
                            )
                        else:
                            m_err = escape((m_res.stderr or m_res.stdout or "")[:200])
                            console.print(f"  {stamp_warn('MIGRATION')} Alembic warning: {m_err}")
                    except Exception as m_err:
                        console.print(f"  {stamp_warn('MIGRATION')} Failed to run alembic: {escape(str(m_err))}")
        else:
            parsed_db = urlparse(curr_db)
            masked_host = f"{parsed_db.scheme}://***@{parsed_db.hostname or 'localhost'}{parsed_db.path}"
            console.print(f"  {stamp_ok('DATABASE')} PostgreSQL already configured ({escape(masked_host)}).")

        # ── 2. Dashboard Frontend (Node.js & npm install) ──
        console.print(f"\n{stamp_info('DASHBOARD')} [bold {BRASS}]Phase 2: React 19 Web Dashboard[/]")
        skip_npm = getattr(args, "skip_npm", False)
        frontend_dir = os.path.join(base_dir, "frontend")
        node_bin = shutil.which("node")
        npm_bin = shutil.which("npm")

        if skip_npm:
            console.print(f"  [{MUTED}]Skipping npm dependencies install per flag.[/{MUTED}]")
        elif not npm_bin:
            console.print(f"  {stamp_warn('NODE MISSING')} npm/Node.js is not found on PATH.")
            console.print(
                f"  [{MUTED}]Please install Node.js (v18+) from https://nodejs.org to use the Web Dashboard.[/{MUTED}]"
            )
        else:
            node_modules = os.path.join(frontend_dir, "node_modules")
            node_modules_exists = await asyncio.to_thread(os.path.exists, node_modules)
            should_install_npm = (not node_modules_exists) or (
                True if auto_yes else Confirm.ask("Install/update Web Dashboard npm dependencies?", default=True)
            )
            if should_install_npm:
                console.print(f"  {stamp_info('NPM')} Installing dashboard dependencies in {frontend_dir}...")
                try:
                    npm_cmd = "npm.cmd" if sys.platform == "win32" else "npm"
                    proc = await asyncio.create_subprocess_exec(
                        npm_cmd,
                        "install",
                        "--silent",
                        cwd=frontend_dir,
                        stdout=asyncio.subprocess.PIPE,
                        stderr=asyncio.subprocess.PIPE,
                    )
                    _stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=300)
                    if proc.returncode == 0:
                        console.print(f"  {stamp_ok('NPM')} Web Dashboard dependencies ready.")
                    else:
                        stderr_txt = (stderr_b or b"").decode("utf-8", errors="replace")[:200]
                        console.print(f"  {stamp_warn('NPM')} npm install reported warnings: {escape(stderr_txt)}")
                except Exception as npm_err:
                    console.print(f"  {stamp_warn('NPM')} Could not run npm: {escape(str(npm_err))}")
            else:
                console.print(f"  {stamp_ok('NPM')} node_modules already exists.")

        # ── 3. 9Router AI Gateway ──
        console.print(f"\n{stamp_info('9ROUTER')} [bold {BRASS}]Phase 3: 9Router AI Gateway[/]")
        npx_bin = shutil.which("npx")
        router_bin = shutil.which("9router")
        if router_bin or npx_bin:
            enable_9r = (
                True
                if auto_yes
                else Confirm.ask(
                    "Enable 9Router AI Gateway (localhost:20128) for smart model load balancing?", default=True
                )
            )
            if enable_9r:
                settings_updates.setdefault("llm", {}).setdefault("nine_router", {})["enabled"] = True
                console.print(f"  {stamp_ok('9ROUTER')} 9Router enabled in configuration.")
        else:
            console.print(f"  [{MUTED}]npx not found. 9Router can be enabled later after installing Node.js.[/{MUTED}]")

        # ── 4. TimesFM Volatility Weights (Optional) ──
        console.print(f"\n{stamp_info('TIMESFM')} [bold {BRASS}]Phase 4: Google TimesFM 3.0 Forecasting[/]")
        skip_weights = getattr(args, "skip_weights", False)
        if not skip_weights:
            weights_script = os.path.join(base_dir, "scripts", "download_timesfm_weights.py")
            if await asyncio.to_thread(os.path.exists, weights_script):
                dl_weights = (
                    False
                    if auto_yes
                    else Confirm.ask(
                        "Download Google TimesFM 3.0 model weights (~1.3 GB from Hugging Face)?", default=False
                    )
                )
                if dl_weights:
                    try:
                        console.print(f"  {stamp_info('WEIGHTS')} Running download_timesfm_weights.py...")
                        w_res = await asyncio.to_thread(
                            subprocess.run, [sys.executable, weights_script], cwd=base_dir, timeout=600
                        )
                        if w_res.returncode == 0:
                            console.print(f"  {stamp_ok('TIMESFM')} Weights successfully downloaded and verified.")
                        else:
                            console.print(
                                f"  {stamp_warn('TIMESFM')} TimesFM weights download completed with non-zero exit code."
                            )
                    except Exception as w_err:
                        console.print(
                            f"  {stamp_warn('TIMESFM')} Could not execute weights script: {escape(str(w_err))}"
                        )
            else:
                console.print(
                    f"  [{MUTED}]TimesFM download script not found at scripts/download_timesfm_weights.py.[/{MUTED}]"
                )
        else:
            console.print(f"  [{MUTED}]Skipped TimesFM weights download.[/{MUTED}]")

        # ── 5. Save Configuration & Marker ──
        console.print(f"\n{stamp_info('PERSIST')} [bold {BRASS}]Finalizing Upgrade Settings[/]")
        if env_updates:
            target_env = EnvFileManager.get_active_env_path()
            EnvFileManager.update_env_values(env_updates, env_path=target_env, allow_bootstrap_vars=True)
            for k, v in env_updates.items():
                os.environ[k] = v
            console.print(f"  {stamp_ok('ENV')} Environment credentials updated in {escape(target_env)}.")

        from monika.core.config.settings import resolve_config_path

        settings_path = resolve_config_path()

        try:
            AtomicConfigWriter.update_in_place(settings_path, settings_updates)
            console.print(f"  {stamp_ok('SETTINGS')} settings.yaml updated with Full Package tier.")
        except Exception as e:
            console.print(
                f"  {stamp_warn('SETTINGS')} Could not atomically update {escape(str(settings_path))}: {escape(str(e))}"
            )

        # Update .monika_tier file
        try:
            root_dir = base_dir
            if os.path.basename(root_dir) == "trading-agent":
                root_dir = os.path.dirname(root_dir)

            def _write_tier_file_sync(path: str) -> None:
                with open(path, "w", encoding="utf-8") as f:
                    f.write("full\n")

            tier_file = os.path.join(root_dir, ".monika_tier")
            await asyncio.to_thread(_write_tier_file_sync, tier_file)
        except Exception as tier_err:
            console.print(f"  {stamp_warn('TIER')} Could not write .monika_tier: {escape(str(tier_err))}")

        # ── 6. Run Doctor Check ──
        console.print(f"\n{stamp_info('DOCTOR')} Running system diagnostics verification...")
        from monika.interfaces.cli.doctor import CliSystemDoctor

        doc = CliSystemDoctor(fix=True, live_probes=True, verbose=False)
        await doc.run_diagnostics()
        doc_exit = doc.render_report()

        console.print(f"\n[{PHOSPHOR_AMBER}]══════════════════════════════════════════════════════════════[/]")
        console.print(f"{stamp_ok('UPGRADE COMPLETE')} Monika is now upgraded to FULL PACKAGE!")
        console.print(f"[{MUTED}]You can now launch all systems including Web Dashboard:[/{MUTED}]")
        console.print(f"  • Windows: [bold {BRASS}]start_monika.bat[/]")
        console.print(f"  • Linux:   [bold {BRASS}]./start_monika.sh[/]")
        console.print(f"[{PHOSPHOR_AMBER}]══════════════════════════════════════════════════════════════[/]\n")
        return doc_exit
