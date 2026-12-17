"""
Hardware, Broker, Database, and LLM Connection Probes for SetupWizard.
"""

from __future__ import annotations

import logging
import os
import re
import sys
from typing import Any, Dict, Optional

logger = logging.getLogger("TradingAgent.CLI.SetupWizard")

_PASTE_CLEANER = re.compile(r"\x1b\[\s*200~|\x1b\[\s*201~")


def clean_terminal_input(val: str) -> str:
    """Strip bracketed paste escape sequences and surrounding whitespace."""
    if not val:
        return ""
    return _PASTE_CLEANER.sub("", str(val)).strip()


def detect_mt5_path() -> Optional[str]:
    """Automatically find standard MetaTrader 5 terminal64.exe on host system."""
    if sys.platform != "win32":
        linux_candidates = [
            "/opt/mt5/terminal64.exe",
            os.path.expanduser("~/.wine/drive_c/Program Files/MetaTrader 5/terminal64.exe"),
            os.path.expanduser("~/.wine/drive_c/Program Files (x86)/MetaTrader 5/terminal64.exe"),
            "/wine/prefix/drive_c/Program Files/MetaTrader 5/terminal64.exe",
        ]
        for cand in linux_candidates:
            if os.path.exists(cand):
                return cand
        return None
    candidates = [
        r"C:\Program Files\MetaTrader 5\terminal64.exe",
        r"C:\Program Files\FBS MetaTrader 5\terminal64.exe",
        r"C:\Program Files\Exness MetaTrader 5\terminal64.exe",
        r"C:\Program Files\IC Markets MetaTrader 5\terminal64.exe",
        r"C:\Program Files\Pepperstone MetaTrader 5\terminal64.exe",
        r"C:\Program Files (x86)\MetaTrader 5\terminal64.exe",
    ]
    for c in candidates:
        if os.path.exists(c):
            return c

    scan_dirs = []
    for env_var in ("ProgramFiles", "ProgramFiles(x86)", "ProgramW6432", "LOCALAPPDATA"):
        base = os.environ.get(env_var)
        if base and os.path.exists(base):
            scan_dirs.append(base)
            programs_sub = os.path.join(base, "Programs")
            if os.path.exists(programs_sub):
                scan_dirs.append(programs_sub)

    for base in scan_dirs:
        try:
            for item in os.listdir(base):
                full_item = os.path.join(base, item)
                if os.path.isdir(full_item):
                    cand = os.path.join(full_item, "terminal64.exe")
                    if os.path.exists(cand):
                        return cand
        except Exception as exc:
            logger.debug("MT5 terminal search probe skipped: %s", exc)
    return None


def detect_9router_status() -> Dict[str, Any]:
    """Check if Node.js/npx and 9router AI Gateway are available on the system."""
    import shutil
    import urllib.request

    node_installed = shutil.which("node") is not None
    npx_installed = shutil.which("npx") is not None
    router_bin = shutil.which("9router") is not None

    running = False
    try:
        req = urllib.request.Request("http://localhost:20128/v1/models", headers={"User-Agent": "Monika-Setup"})
        with urllib.request.urlopen(req, timeout=0.8) as resp:
            if resp.status == 200:
                running = True
    except Exception:
        running = False

    return {
        "node": node_installed,
        "npx": npx_installed,
        "router_installed": router_bin or npx_installed,
        "running": running,
    }


def get_missing_setup_items() -> Dict[str, bool]:
    """Detects missing environment or critical configuration items."""
    llm_env_keys = {"GEMINI_API_KEY", "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GROQ_API_KEY"}
    try:
        from monika.core.models.store import ModelCatalogStore

        snap = ModelCatalogStore.get_instance().get_snapshot()
        for prov in snap.provider_index.values():
            if prov.enabled and prov.api_key_env:
                llm_env_keys.add(prov.api_key_env)
    except OSError, ValueError, RuntimeError:
        logger.debug("Optional UDMC setup key lookup skipped; using core env keys.")

    return {
        "mt5": not bool(os.environ.get("MT5_ACCOUNT") and os.environ.get("MT5_PASSWORD")),
        "db": not bool(os.environ.get("DATABASE_URL")),
        "llm": not any(os.environ.get(k) for k in llm_env_keys),
    }


def test_mt5_connection(account: str, password: str, server: str, path: str) -> bool:
    """Performs live MT5 terminal handshake and checks AlgoTrading status."""
    from monika.application.services.onboarding_service import OnboardingService
    from monika.interfaces.cli.theme import (
        BRASS,
        MUTED,
        get_console,
        stamp_err,
        stamp_info,
        stamp_ok,
        stamp_warn,
    )

    console = get_console()
    console.print(f"{stamp_info('PROBE')} Initializing MetaTrader 5 terminal...")
    diag = OnboardingService.probe_mt5_connection(account, password, server, path)
    if not diag.get("ok"):
        stage = diag.get("stage", "unknown")
        err = diag.get("error", "unknown error")
        if stage == "import":
            console.print(f"{stamp_err('MT5 PKG')} MetaTrader5 Python package or mt5linux bridge is not installed.")
        elif stage == "initialize":
            console.print(f"{stamp_err('INIT FAIL')} MT5 initialize failed: {err}")
        elif stage == "login":
            console.print(f"{stamp_err('LOGIN FAIL')} Login failed for account {account} on server '{server}': {err}")
        else:
            console.print(f"{stamp_err('MT5 FAIL')} MT5 probe failed ({stage}): {err}")
        return False

    console.print(f"\n  [bold {BRASS}]Broker:[/] {diag.get('company', '')} ({diag.get('server') or server})")
    console.print(f"  [bold {BRASS}]Account:[/] {diag.get('login')}")
    console.print(
        f"  [bold {BRASS}]Balance:[/] {float(diag.get('balance') or 0.0):.2f} {diag.get('currency', 'USD')} (Leverage 1:{diag.get('leverage', 100)})"
    )
    if not diag.get("trade_allowed"):
        console.print(f"\n{stamp_warn('ALGO TRADING OFF')} 'Algo Trading' button in MT5 toolbar is currently DISABLED!")
        console.print(
            f"  [{MUTED}]Automated order execution requires Algo Trading. Click 'Algo Trading' in MT5 toolbar so it turns green.[/]"
        )
    else:
        console.print(f"{stamp_ok('ALGO TRADING')} Automated trading is enabled in MT5 terminal.")

    probe_sym = diag.get("probe_symbol")
    if probe_sym:
        console.print(
            f"{stamp_ok('MARKET WATCH')} Symbol {probe_sym} active (Spread: {diag.get('probe_spread')} points)"
        )

    console.print(f"{stamp_ok('HANDSHAKE')} MT5 Broker connection test successful!\n")
    return True


def test_db_connection(db_url: str) -> bool:
    """Tests database connection string with simple SELECT 1."""
    from monika.interfaces.cli.theme import get_console, stamp_err, stamp_info, stamp_ok

    console = get_console()
    console.print(f"{stamp_info('PROBE')} Testing database connectivity...")
    try:
        import asyncio
        import concurrent.futures

        from monika.application.services.onboarding_service import OnboardingService

        async def _ping() -> Optional[str]:
            return await OnboardingService.test_database_connectivity(db_url)

        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None

        if loop and loop.is_running():
            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
                future = executor.submit(lambda: asyncio.run(_ping()))
                err = future.result(timeout=10.0)
        else:
            err = asyncio.run(_ping())

        if err is not None:
            console.print(f"{stamp_err('DB FAIL')} Database connection failed: {err}\n")
            return False

        console.print(f"{stamp_ok('DATABASE')} Database connection successful (SELECT 1 OK).\n")
        return True
    except Exception as e:
        console.print(f"{stamp_err('DB FAIL')} Database connection failed: {e}\n")
        return False


def test_llm_connection(provider: str, api_key: str) -> bool:
    """Sends a 1-token lightweight completion to verify API key validity (fail-closed on unknown provider)."""
    from monika.interfaces.cli.theme import get_console, stamp_err, stamp_info, stamp_ok

    console = get_console()
    norm_provider = (provider or "").strip().lower()
    console.print(f"{stamp_info('PROBE')} Testing {provider} API key validity...")
    try:
        if norm_provider == "gemini":
            import importlib

            genai = importlib.import_module("google.genai")

            client = genai.Client(api_key=api_key)
            client.models.generate_content(
                model="gemini-3.5-flash",
                contents="ping",
            )
            console.print(f"{stamp_ok('LLM OK')} Gemini API key is valid.\n")
            return True
        if norm_provider == "anthropic":
            import anthropic

            client = anthropic.Anthropic(api_key=api_key)
            client.messages.create(
                model="claude-3-5-haiku-20241022",
                max_tokens=1,
                messages=[{"role": "user", "content": "ping"}],
            )
            console.print(f"{stamp_ok('LLM OK')} Anthropic API key is valid.\n")
            return True
        if norm_provider in ("openai", "groq"):
            import openai

            base_url = "https://api.groq.com/openai/v1" if norm_provider == "groq" else None
            client = openai.OpenAI(api_key=api_key, base_url=base_url)
            model = "llama-3.1-8b-instant" if norm_provider == "groq" else "gpt-4o-mini"
            client.chat.completions.create(
                model=model,
                max_tokens=1,
                messages=[{"role": "user", "content": "ping"}],
            )
            console.print(f"{stamp_ok('LLM OK')} {norm_provider.title()} API key is valid.\n")
            return True
        from monika.core.models.store import ModelCatalogStore

        snap = ModelCatalogStore.get_instance().get_snapshot()
        prov_spec = snap.provider_index.get(norm_provider)
        if prov_spec is not None and prov_spec.enabled:
            active_models = [
                m.wire_model
                for m in snap.document.models.values()
                if m.status == "active" and m.provider.split("@", 1)[0].lower() == norm_provider
            ]
            probe_model = active_models[0] if active_models else None
            if probe_model and prov_spec.protocol in ("openai_chat", "openai_responses"):
                import openai

                client = openai.OpenAI(api_key=api_key, base_url=prov_spec.base_url)
                client.chat.completions.create(
                    model=probe_model,
                    max_tokens=1,
                    messages=[{"role": "user", "content": "ping"}],
                )
                console.print(f"{stamp_ok('LLM OK')} {prov_spec.display_name} API key is valid.\n")
                return True
        console.print(f"{stamp_err('LLM FAIL')} Unsupported LLM provider '{provider}'. Failing closed.\n")
        return False
    except Exception as e:
        console.print(f"{stamp_err('LLM FAIL')} {provider} connection test failed: {e}\n")
        return False
