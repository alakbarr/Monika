"""
Broker (MT5) & Database Setup Steps for SetupWizard.
"""

from __future__ import annotations

import os
import secrets
import subprocess
import sys
import time
from typing import Any, Callable, Dict

from rich.prompt import Confirm

from monika.interfaces.cli.wizard.probes import detect_mt5_path, test_db_connection, test_mt5_connection

AskFn = Callable[..., str]


def step_broker(
    *,
    section: str,
    current_step: int,
    env_updates: Dict[str, str],
    settings_updates: Dict[str, Any],
    ask_step: AskFn,
) -> tuple[int, bool]:
    """Execute Step 1 (MT5 Broker Configuration). Returns (next_step, should_continue)."""
    from monika.interfaces.cli.theme import BRASS, MUTED, get_console, stamp_info, stamp_ok, stamp_warn

    if section not in ("all", "mt5"):
        return current_step + 1, True

    console = get_console()
    console.print(
        f"\n{stamp_info('STEP 1/6')} [bold {BRASS}]MetaTrader 5 (MT5) Terminal Configuration[/] [{MUTED}]('s' to skip)[/]"
    )
    console.print(f"  [{MUTED}]Monika streams real-time candlestick quotes and spread data directly from MT5.[/]")
    console.print(
        f"  [{MUTED}]For the Trial Package, a free [bold green]Demo Account[/] is recommended (zero financial risk).[/]\n"
    )

    if sys.platform != "win32":
        console.print(f"\n[{MUTED}]Linux/Unix host detected. Please select MetaTrader 5 execution mode:[/]")
        console.print("  1. [bold green]Paper Trading Sandbox (Recommended - Zero Config, No MT5 needed)[/]")
        console.print("  2. [bold]Headless MT5 via Wine / RPC Bridge[/]")
        console.print("  3. [bold]Remote MT5 Gateway / EA Bridge[/]\n")
        linux_choice = ask_step("Select execution mode [1/2/3]", default="1")
        if linux_choice == "1":
            settings_updates.setdefault("paper_trading", {})["enabled"] = True
            settings_updates.setdefault("execution", {})["adapter_type"] = "mock"
            console.print(f"{stamp_ok('PAPER TRADING')} Paper Trading Sandbox selected (native Linux execution).")
            return current_step + 1, True
        if linux_choice == "3":
            gw_url = ask_step("Remote Gateway URL", default="http://127.0.0.1:8080")
            settings_updates.setdefault("execution", {})["adapter_type"] = "remote_gateway"
            settings_updates["execution"]["remote_gateway_url"] = gw_url
            console.print(f"{stamp_ok('GATEWAY')} Configured remote gateway adapter -> {gw_url}")
            return current_step + 1, True
        rpc_host = ask_step("MT5 RPC Bridge Host", default=os.environ.get("MT5_LINUX_HOST", "127.0.0.1"))
        rpc_port = ask_step("MT5 RPC Bridge Port", default=os.environ.get("MT5_LINUX_PORT", "18812"))
        env_updates["MT5_LINUX_HOST"] = rpc_host
        env_updates["MT5_LINUX_PORT"] = rpc_port
        settings_updates.setdefault("execution", {})["adapter_type"] = "mt5_live"
        console.print(f"{stamp_ok('WINE BRIDGE')} Configured MT5 RPC Bridge -> {rpc_host}:{rpc_port}")

    detected_mt5 = detect_mt5_path()
    while not detected_mt5:
        console.print(f"  {stamp_warn('MT5 NOT FOUND')} MetaTrader 5 was not detected in standard system directories.")
        console.print("\n  [bold cyan]Quick MT5 Setup Guide (Free, ~2 minutes):[/]")
        console.print("    1. Download MT5: [bold underline cyan]https://www.metatrader5.com/en/download[/]")
        console.print("    2. Run the installer and complete MetaTrader 5 installation.")
        console.print(
            "    3. Open MT5 -> Menu [bold]File[/] -> [bold]Open an Account[/] -> select [bold]MetaQuotes-Demo[/]."
        )
        console.print("    4. Create a free demo account (Leverage 1:100, virtual balance).")
        console.print("    5. Note down your Account Number ([bold]Login[/]) and [bold]Password[/].")
        console.print("    6. In the MT5 toolbar, click [bold green]'Algo Trading'[/] so the icon turns green.\n")

        action = ask_step("Enter [r] to re-detect after installing MT5, [s] to skip, or custom path", default="r")
        low = action.lower()
        if low in ("b", "back"):
            console.print(f"  [{MUTED}]Already at the first step. Press [s] to skip MT5 setup if needed.[/]\n")
            continue
        if low == "r":
            detected_mt5 = detect_mt5_path()
            if detected_mt5:
                console.print(f"  {stamp_ok('MT5 FOUND')} Detected at: [bold]{detected_mt5}[/]\n")
                break
            console.print(f"  {stamp_warn('RETRY')} MT5 still not detected. Please verify installation completed.\n")
        elif os.path.exists(action):
            detected_mt5 = action
            console.print(f"  {stamp_ok('MT5 PATH')} Custom path accepted: [bold]{detected_mt5}[/]\n")
            break
        elif low in ("skip", "s"):
            console.print(
                f"  {stamp_warn('SKIP')} MT5 skipped temporarily. Warning: market candlestick data will not update without MT5!\n"
            )
            return current_step + 1, True

    console.print(f"  {stamp_ok('MT5 TERMINAL')} Terminal path: [bold]{detected_mt5}[/]")

    while True:
        curr_acc = os.environ.get("MT5_ACCOUNT", "")
        account = ask_step("MT5 Account Number (Demo or Live login, or 's' to skip)", default=curr_acc)
        if account.lower() in ("b", "back"):
            console.print(f"  [{MUTED}]Already at Step 1 (or enter 's' to skip MT5 setup).[/]")
            continue
        if account.lower() in ("s", "skip"):
            console.print(f"  {stamp_warn('SKIP')} MT5 skipped temporarily.\n")
            return current_step + 1, True
        break

    while True:
        password = ask_step("MT5 Account Password", password=True, default="")
        if password.lower() in ("b", "back"):
            console.print(f"  [{MUTED}]Already at Step 1; leave blank to keep existing or enter password.[/]")
            continue
        break

    while True:
        curr_server = os.environ.get("MT5_SERVER", "MetaQuotes-Demo")
        server = ask_step("MT5 Broker Server Name", default=curr_server)
        if server.lower() in ("b", "back"):
            console.print(f"  [{MUTED}]Already at Step 1; using '{curr_server}' or enter broker server.[/]")
            continue
        break

    mt5_path = detected_mt5 or os.environ.get("MT5_PATH", "")
    if account:
        env_updates["MT5_ACCOUNT"] = str(account)
    if password:
        env_updates["MT5_PASSWORD"] = str(password)
    if server:
        env_updates["MT5_SERVER"] = str(server)
    env_updates["MT5_PATH"] = str(mt5_path)

    if account and password:
        if Confirm.ask("Run live MT5 broker connection test now?", default=True):
            test_mt5_connection(account, password, server, mt5_path)

    return current_step + 1, True


def step_db(
    *,
    section: str,
    installed_tier: str,
    current_step: int,
    env_updates: Dict[str, str],
    ask_step: AskFn,
) -> tuple[int, bool]:
    """Execute Step 2 (Database Configuration)."""
    from monika.core.paths import get_data_dir, get_repo_root
    from monika.interfaces.cli.theme import BRASS, MUTED, get_console, stamp_info, stamp_ok, stamp_warn

    if section not in ("all", "db"):
        return current_step + 1, True

    console = get_console()
    console.print(
        f"\n{stamp_info('STEP 2/6')} [bold {BRASS}]Database Connection & Storage Engine[/] [{MUTED}]('b' to go back)[/]"
    )

    data_dir = str(get_data_dir())
    db_file = os.path.join(data_dir, "monika.db").replace("\\", "/")
    sqlite_url = f"sqlite+aiosqlite:///{db_file}"

    if installed_tier == "trial":
        env_updates["DATABASE_URL"] = sqlite_url
        console.print(f"  {stamp_ok('DATABASE')} [bold green]Zero-Config SQLite[/] selected for Trial Package.")
        console.print(f"  [{MUTED}]Storage path: [bold]{db_file}[/][/]")
        console.print(
            f"  [{MUTED}]No PostgreSQL server installation needed. Upgrade anytime via `python -m monika.interfaces.cli.main upgrade`.[/]\n"
        )
        return current_step + 1, True

    console.print(f"  1. [bold green]SQLite (Zero-Config)[/]: Fast local file storage at {db_file}")
    console.print(
        f"  2. [bold {BRASS}]PostgreSQL 16+ (Production-Grade)[/]: Required for multi-process or live trading."
    )
    db_choice = ask_step("Select database engine (1=SQLite / 2=PostgreSQL)", default="2")
    if db_choice.lower() in ("b", "back"):
        return max(1, current_step - 1), True

    if db_choice == "2":
        curr_db = os.environ.get("DATABASE_URL", "postgresql+asyncpg://postgres:postgres@localhost:5432/monika_trading")
        db_url = ask_step("PostgreSQL Connection URL (asyncpg format)", default=curr_db)
        if db_url.lower() in ("b", "back"):
            return max(1, current_step - 1), True
    else:
        db_url = sqlite_url
        console.print(f"  {stamp_ok('DATABASE')} Using zero-config SQLite: [bold]{db_file}[/]")

    if db_url:
        env_updates["DATABASE_URL"] = db_url
        db_ok = True
        if db_choice == "2" and Confirm.ask("Test PostgreSQL connectivity now?", default=False):
            db_ok = test_db_connection(db_url)

        if not db_ok:
            if Confirm.ask(
                "PostgreSQL connection failed. Would you like to spawn a local PostgreSQL Docker container?",
                default=True,
            ):
                try:
                    pg_password = secrets.token_urlsafe(24)
                    console.print(f"{stamp_info('DOCKER')} Spawning PostgreSQL Docker container (monika-postgres)...")
                    run_res = subprocess.run(
                        [
                            "docker",
                            "run",
                            "-d",
                            "--name",
                            "monika-postgres",
                            "-e",
                            f"POSTGRES_PASSWORD={pg_password}",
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
                        console.print(f"{stamp_ok('DOCKER')} Container monika-postgres started! Waiting 3s...")
                        time.sleep(3)
                        db_url = f"postgresql+asyncpg://postgres:{pg_password}@localhost:5432/monika_trading"
                        env_updates["DATABASE_URL"] = db_url
                        test_db_connection(db_url)
                    else:
                        console.print(f"{stamp_warn('DOCKER')} Docker failed: {run_res.stderr or run_res.stdout}")
                except Exception as d_err:
                    console.print(f"{stamp_warn('DOCKER')} Could not run docker: {d_err}")

        if Confirm.ask("Run database migrations (alembic upgrade head) now?", default=True):
            try:
                console.print(f"{stamp_info('ALEMBIC')} Running database migrations...")
                repo_root = str(get_repo_root())
                mig_env = {**os.environ, "DATABASE_URL": db_url}
                res = subprocess.run(
                    [sys.executable, "-m", "alembic", "upgrade", "head"],
                    cwd=repo_root,
                    env=mig_env,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=60,
                )
                if res.returncode == 0:
                    console.print(f"{stamp_ok('MIGRATION')} Database schema migrated to latest head.")
                else:
                    console.print(f"{stamp_warn('MIGRATION')} Alembic warning/error: {res.stderr or res.stdout}")
            except Exception as mig_err:
                console.print(f"{stamp_warn('MIGRATION')} Could not execute alembic automatically: {mig_err}")

    return current_step + 1, True
