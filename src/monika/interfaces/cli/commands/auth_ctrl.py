# ==============================================================================
# File: interfaces/cli/commands/auth_ctrl.py
# ==============================================================================

"""
CLI Authentication Controller for Subscription & OAuth Providers.
Handles interactive login, credential adoption, token status inspection,
and logout for Z.AI (GLM), Gemini (Antigravity), Claude, and ChatGPT (Codex).
"""

from __future__ import annotations

import getpass
import json
import logging
import os
import secrets
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import TYPE_CHECKING, Any, Optional

from rich.console import Console
from rich.table import Table

from monika.interfaces.cli.theme import (
    BEAR_LOSS,
    BRASS,
    BULL_PROFIT,
    MUTED,
    get_console,
    get_ledger_box,
    stamp_err,
    stamp_info,
    stamp_ok,
    stamp_warn,
)

if TYPE_CHECKING:
    from monika.core.security.credential_vault import vault

DEFAULT_ANTIGRAVITY_PROXY_URL = "http://127.0.0.1:8877/v1"


def _get_auth() -> Any:
    from monika.application.services.cli_runtime_service import CliRuntimeService

    return CliRuntimeService.get_auth_module()


def _ensure_auth_imported() -> None:
    from monika.interfaces.cli.context import silence_cli_console_logs

    silence_cli_console_logs()
    if "vault" not in globals():
        from monika.core.security.credential_vault import vault

        globals()["vault"] = vault


def check_antigravity_bridge_health(*args: Any, **kwargs: Any) -> Any:
    return _get_auth().check_antigravity_bridge_health(*args, **kwargs)


def clear_isolated_profile_tokens(*args: Any, **kwargs: Any) -> Any:
    return _get_auth().clear_isolated_profile_tokens(*args, **kwargs)


def clear_oauth_accounts(*args: Any, **kwargs: Any) -> Any:
    return _get_auth().clear_oauth_accounts(*args, **kwargs)


def cross_process_auth_lock(*args: Any, **kwargs: Any) -> Any:
    return _get_auth().cross_process_auth_lock(*args, **kwargs)


def delete_oauth_tokens(*args: Any, **kwargs: Any) -> Any:
    return _get_auth().delete_oauth_tokens(*args, **kwargs)


def probe_opencode_cli_readiness(*args: Any, **kwargs: Any) -> dict[str, Any]:
    return _get_auth().probe_opencode_cli_readiness(*args, **kwargs)


def ensure_isolated_profile_dir(*args: Any, **kwargs: Any) -> Any:
    return _get_auth().ensure_isolated_profile_dir(*args, **kwargs)


def exchange_codex_code(*args: Any, **kwargs: Any) -> Any:
    return _get_auth().exchange_codex_code(*args, **kwargs)


def find_agy_binary(*args: Any, **kwargs: Any) -> Any:
    return _get_auth().find_agy_binary(*args, **kwargs)


def get_antigravity_home(*args: Any, **kwargs: Any) -> Any:
    return _get_auth().get_antigravity_home(*args, **kwargs)


def get_codex_cli_auth_path(*args: Any, **kwargs: Any) -> Any:
    return _get_auth().get_codex_cli_auth_path(*args, **kwargs)


def get_oauth_accounts(*args: Any, **kwargs: Any) -> Any:
    return _get_auth().get_oauth_accounts(*args, **kwargs)


def get_oauth_tokens(*args: Any, **kwargs: Any) -> Any:
    return _get_auth().get_oauth_tokens(*args, **kwargs)


def get_token_expiry_timestamp(*args: Any, **kwargs: Any) -> Any:
    return _get_auth().get_token_expiry_timestamp(*args, **kwargs)


def is_antigravity_installed(*args: Any, **kwargs: Any) -> Any:
    return _get_auth().is_antigravity_installed(*args, **kwargs)


def is_token_expiring(*args: Any, **kwargs: Any) -> Any:
    return _get_auth().is_token_expiring(*args, **kwargs)


def poll_codex_authorization(*args: Any, **kwargs: Any) -> Any:
    return _get_auth().poll_codex_authorization(*args, **kwargs)


def prepare_profile_environment(*args: Any, **kwargs: Any) -> Any:
    return _get_auth().prepare_profile_environment(*args, **kwargs)


def probe_agy_cli_auth_status(*args: Any, **kwargs: Any) -> Any:
    return _get_auth().probe_agy_cli_auth_status(*args, **kwargs)


def read_codex_cli_credentials(*args: Any, **kwargs: Any) -> Any:
    return _get_auth().read_codex_cli_credentials(*args, **kwargs)


def request_codex_device_code(*args: Any, **kwargs: Any) -> Any:
    return _get_auth().request_codex_device_code(*args, **kwargs)


def resolve_profile_paths(*args: Any, **kwargs: Any) -> Any:
    return _get_auth().resolve_profile_paths(*args, **kwargs)


def save_oauth_tokens(*args: Any, **kwargs: Any) -> Any:
    return _get_auth().save_oauth_tokens(*args, **kwargs)


def __getattr__(name: str) -> Any:
    _ensure_auth_imported()
    if name in globals():
        return globals()[name]
    raise AttributeError(f"module '{__name__}' has no attribute '{name}'")


logger = logging.getLogger("TradingAgent.CLI.Auth")
console = get_console()

GREEN = "green"
RED = "red"
YELLOW = "yellow"
CYAN = "cyan"


def handle_auth_command(args) -> int:
    """Entrypoint dispatcher for 'monika auth' subcommands."""
    action = getattr(args, "auth_action", None)
    if not action or action == "status":
        return show_auth_status()
    if action == "login":
        provider = getattr(args, "provider", None)
        api_key = getattr(args, "api_key", None)
        no_input = bool(getattr(args, "no_input", False))
        profile = str(getattr(args, "profile", "default") or "default")
        return login_provider(provider, api_key=api_key, no_input=no_input, profile=profile)
    if action == "logout":
        provider = getattr(args, "provider", None)
        profile = str(getattr(args, "profile", "default") or "default")
        return logout_provider(provider, profile=profile)

    console.print(f"{stamp_err('ERROR')} Unknown auth action: {action}")
    return 1


def show_auth_status() -> int:
    """Display comprehensive status table for all supported subscription & OAuth providers."""
    _ensure_auth_imported()
    from monika.interfaces.cli.context import silence_cli_console_logs

    silence_cli_console_logs()
    logging.getLogger("monika.infrastructure.database.db").setLevel(logging.WARNING)
    console.print(f"\n[bold {BRASS}]=== MONIKA SUBSCRIPTION & OAUTH PROVIDERS STATUS ===[/]\n")

    is_compact = (getattr(console, "width", 120) or 120) < 100
    table = Table(
        show_header=True,
        header_style=f"bold {CYAN}",
        box=get_ledger_box(),
        expand=is_compact,
    )
    if is_compact:
        table.add_column("Provider", min_width=8, max_width=13, no_wrap=True)
        table.add_column("Protocol", min_width=10, ratio=2, overflow="fold")
        table.add_column("Auth Status", min_width=11, ratio=2, overflow="fold")
        table.add_column("Session", min_width=9, ratio=1, overflow="fold")
        table.add_column("Details", min_width=14, ratio=2, overflow="fold")
    else:
        table.add_column("Provider", min_width=12, no_wrap=True)
        table.add_column("Type / Protocol", min_width=18, ratio=2)
        table.add_column("Auth Status", min_width=16, no_wrap=True)
        table.add_column("Session / Expiry", min_width=16, ratio=1)
        table.add_column("Details", min_width=20, ratio=2)

    # 1. Z.AI / GLM
    zai_key = vault.get_secret("ZAI_API_KEY") or vault.get_secret("GLM_API_KEY")
    zai_oauth = get_oauth_tokens("zai")
    if zai_key or (isinstance(zai_oauth, dict) and zai_oauth.get("api_key")):
        zai_status = f"[{GREEN}]ACTIVE (Configured)[/]"
        zai_expiry = f"[{MUTED}]Subscription API Key[/]"
        zai_detail = f"[{MUTED}]Z.AI Coding Plan / PaaS[/]"
    else:
        zai_status = f"[{YELLOW}]NOT CONFIGURED[/]"
        zai_expiry = "—"
        zai_detail = "Run 'monika auth login zai'"
    table.add_row("Z.AI (GLM)", "GLM Coding Plan / PaaS", zai_status, zai_expiry, zai_detail)

    # 2. OpenCode (Free Tier Local ACP + Go/Console API Key)
    opencode_key = vault.get_secret("OPENCODE_API_KEY") or os.getenv("OPENCODE_API_KEY")
    oc_oauth = get_oauth_tokens("opencode")
    has_oc_key = bool(opencode_key or (isinstance(oc_oauth, dict) and oc_oauth.get("api_key")))
    try:
        oc_cli = probe_opencode_cli_readiness(timeout=2.0)
    except Exception:
        oc_cli = {"binary": None, "version": None, "v2_ready": False}
    oc_v2_ready = bool(oc_cli.get("v2_ready", False))
    oc_ver = str(oc_cli.get("version") or "v2")
    if has_oc_key and oc_v2_ready:
        oc_status = f"[{GREEN}]ACTIVE (API Key + Free ACP)[/]"
        oc_expiry = f"[{MUTED}]API Key + Keyless ACP[/]"
        oc_detail = f"[{MUTED}]OpenCode Go/Console + {oc_ver} Free ACP[/]"
    elif has_oc_key:
        oc_status = f"[{GREEN}]ACTIVE (Configured)[/]"
        oc_expiry = f"[{MUTED}]Subscription API Key[/]"
        oc_detail = f"[{MUTED}]OpenCode Go / Console API[/]"
    elif oc_v2_ready:
        oc_status = f"[{GREEN}]ACTIVE (Free Tier ACP — No Key)[/]"
        oc_expiry = f"[{MUTED}]Keyless Local CLI[/]"
        oc_detail = f"[{MUTED}]OpenCode {oc_ver} local ACP (Free models: $0)[/]"
    else:
        oc_status = f"[{YELLOW}]NOT CONFIGURED[/]"
        oc_expiry = "—"
        oc_detail = "Install @opencode/cli (Free) or run 'monika auth login opencode' (Go/Console)"
    table.add_row("OpenCode", "Free Tier ACP / Go / Console", oc_status, oc_expiry, oc_detail)

    # 3. Google Antigravity (Official ACP CLI — Isolated Multi-Profile)
    from monika.core.config.antigravity_spec import resolve_configured_antigravity_profiles

    try:
        from monika.core.config.settings import load_settings

        ag_profiles = resolve_configured_antigravity_profiles(load_settings().get("llm"))
    except Exception:
        ag_profiles = resolve_configured_antigravity_profiles(None)

    legacy_accounts = get_oauth_accounts("antigravity")
    legacy_rec = get_oauth_tokens("antigravity")
    health = check_antigravity_bridge_health(timeout=0.6)
    live_profiles = health.get("profiles") if isinstance(health.get("profiles"), dict) else {}
    installed = is_antigravity_installed()
    agy_bin = find_agy_binary()
    legacy_note = (
        " [WARN: purge legacy vault tokens via 'monika auth logout antigravity']"
        if (legacy_accounts or legacy_rec)
        else ""
    )

    for pid, spec in ag_profiles.items():
        row_label = "Antigravity" if pid == "default" else f"Antigravity@{pid}"
        proto_label = f"ACP ({spec.auth_method}, {spec.storage_mode})"
        live = live_profiles.get(pid) if isinstance(live_profiles.get(pid), dict) else None
        if not spec.enabled:
            agy_status = f"[{MUTED}]DISABLED[/]"
            agy_expiry = "—"
            agy_detail = f"Profile '{pid}' disabled in settings.yaml"
        elif live and live.get("authenticated"):
            tier_txt = live.get("tier") or "ACP Connected"
            agy_status = f"[{GREEN}]ONLINE ({tier_txt})[/]"
            agy_expiry = f"[{GREEN}]Isolated Session[/]"
            agy_detail = f"[{GREEN}]{health.get('proxy_url') or DEFAULT_ANTIGRAVITY_PROXY_URL}[/]{legacy_note if pid == 'default' else ''}"
        elif pid == "default" and health.get("running") and health.get("authenticated"):
            tier_txt = health.get("tier") or "ACP Connected"
            agy_status = f"[{GREEN}]ONLINE ({tier_txt})[/]"
            agy_expiry = f"[{GREEN}]Isolated Session[/]"
            agy_detail = f"[{GREEN}]{health.get('proxy_url') or DEFAULT_ANTIGRAVITY_PROXY_URL}[/]{legacy_note}"
        elif installed:
            cli_probe = probe_agy_cli_auth_status(timeout=8.0, profile=spec, profile_id=pid)
            if cli_probe.get("authenticated"):
                tier_txt = cli_probe.get("tier") or "Authenticated"
                agy_status = f"[{GREEN}]AUTHENTICATED ({tier_txt})[/]"
                agy_expiry = f"[{GREEN}]Isolated Session[/]"
                agy_detail = f"[{MUTED}]Bridge idle (auto-starts on run); CLI: {agy_bin}[/]{legacy_note if pid == 'default' else ''}"
            else:
                agy_status = f"[{YELLOW}]READY TO LOGIN[/]"
                agy_expiry = f"[{MUTED}]{agy_bin or get_antigravity_home()}[/]"
                prof_flag = "" if pid == "default" else f" --profile {pid}"
                agy_detail = f"Run 'monika auth login antigravity{prof_flag}'{legacy_note if pid == 'default' else ''}"
        else:
            agy_status = f"[{MUTED}]NOT INSTALLED[/]"
            agy_expiry = "—"
            agy_detail = f"Install Antigravity CLI ('agy') & run 'monika auth login antigravity'{legacy_note if pid == 'default' else ''}"
        table.add_row(row_label, proto_label, agy_status, agy_expiry, agy_detail)

    # 4. Claude (Official Anthropic API Key)
    api_key = vault.get_secret("ANTHROPIC_API_KEY")

    if api_key:
        c_status = f"[{GREEN}]ACTIVE (API Key)[/]"
        c_expiry = f"[{MUTED}]Official Anthropic API Key[/]"
        c_detail = "ANTHROPIC_API_KEY configured"
    else:
        c_status = f"[{YELLOW}]NOT CONFIGURED[/]"
        c_expiry = "—"
        c_detail = "Run 'monika auth login claude' or set ANTHROPIC_API_KEY"
    table.add_row("Claude", "Official Anthropic API Key", c_status, c_expiry, c_detail)

    # 5. ChatGPT (OpenAI Codex)
    codex_rec = get_oauth_tokens("codex")
    codex_cli = read_codex_cli_credentials()
    if codex_rec and codex_rec.get("access_token"):
        exp_ts = get_token_expiry_timestamp(codex_rec)
        if is_token_expiring(codex_rec, fail_closed=True):
            cx_status = f"[{YELLOW}]EXPIRING / REFRESHABLE[/]"
        else:
            cx_status = f"[{GREEN}]ACTIVE (Codex OAuth)[/]"
        cx_expiry = _format_expiry(exp_ts)
        cx_detail = f"Source: {codex_rec.get('source', 'oauth')}"
    elif codex_cli:
        cx_status = f"[{CYAN}]READY TO ADOPT[/]"
        cx_expiry = f"[{MUTED}]Codex CLI Found[/]"
        cx_detail = "Run 'monika auth login codex'"
    else:
        cx_status = f"[{YELLOW}]NOT CONFIGURED[/]"
        cx_expiry = "—"
        cx_detail = "Run 'monika auth login codex'"
    table.add_row("ChatGPT", "OpenAI Codex OAuth", cx_status, cx_expiry, cx_detail)

    # 6. Claude Agent SDK CLI
    import shutil

    claude_bin = shutil.which("claude")
    if claude_bin:
        ca_status = f"[{CYAN}]CLI DETECTED[/]"
        ca_expiry = f"[{MUTED}]External CLI[/]"
        ca_detail = f"Binary: {claude_bin}"
    else:
        ca_status = f"[{MUTED}]NOT INSTALLED[/]"
        ca_expiry = "—"
        ca_detail = "Install 'claude' CLI for Claude Agent SDK"
    table.add_row("Claude Agent", "Claude Agent SDK CLI", ca_status, ca_expiry, ca_detail)

    console.print(table)

    console.print(f"\n[{MUTED}]Run 'python -m monika.interfaces.cli.main auth login <provider>' to authenticate.[/]\n")
    return 0


def _format_expiry(expiry_ts: Optional[float]) -> str:
    """Format expiration timestamp into human-readable string."""
    if not expiry_ts:
        return f"[{MUTED}]Active[/]"
    diff = expiry_ts - time.time()
    if diff <= 0:
        return f"[{RED}]Expired (Auto-refresh on call)[/]"
    hours = int(diff // 3600)
    minutes = int((diff % 3600) // 60)
    if hours > 24:
        days = hours // 24
        return f"[{GREEN}]Expires in {days}d {hours % 24}h[/]"
    return f"[{GREEN}]Expires in {hours}h {minutes}m[/]"


def login_provider(
    provider: Optional[str],
    api_key: Optional[str] = None,
    no_input: bool = False,
    profile: str = "default",
) -> int:
    """Authenticate with a specific subscription provider."""
    _ensure_auth_imported()
    if not provider:
        console.print(
            f"{stamp_err('ERROR')} Please specify a provider: zai, opencode, antigravity, claude, claude_agent, codex"
        )
        return 1

    p = provider.strip().lower()

    if p in ("zai", "glm", "z-ai", "z.ai"):
        return _login_zai()
    elif p in ("opencode", "opencode_go", "opencode-go"):
        return _login_opencode(api_key=api_key, no_input=no_input)
    elif p in ("claude_agent", "claude-agent", "ca"):
        return _login_claude_agent()
    elif p in ("claude", "anthropic"):
        return _login_claude(api_key=api_key, no_input=no_input)
    elif p in ("codex", "chatgpt", "openai"):
        return _login_codex()
    elif p in ("antigravity", "agy"):
        return _login_antigravity(no_input=no_input, profile=profile)
    elif p == "gemini":
        console.print(
            f"{stamp_info('INFO')} Google AI Studio Gemini uses API keys (`GEMINI_API_KEY` / `GEMINI_API_KEYS` in `.env`)."
        )
        console.print(f"  [{MUTED}]To authenticate Google Antigravity CLI, run: monika auth login antigravity[/]\n")
        return 1
    else:
        console.print(
            f"{stamp_err('ERROR')} Unknown provider '{provider}'. Choose from: zai, opencode, antigravity, claude, claude_agent, codex"
        )
        return 1


def _login_claude_agent() -> int:
    from monika.interfaces.cli.commands.auth_providers import login_claude_agent

    return login_claude_agent()


def _login_opencode(api_key: Optional[str] = None, no_input: bool = False) -> int:
    from monika.interfaces.cli.commands.auth_providers import login_opencode

    return login_opencode(api_key=api_key, no_input=no_input)


def _login_zai() -> int:
    from monika.interfaces.cli.commands.auth_providers import login_zai

    return login_zai()


def _login_claude(api_key: Optional[str] = None, no_input: bool = False) -> int:
    from monika.interfaces.cli.commands.auth_providers import login_claude

    return login_claude(api_key=api_key, no_input=no_input)


def _login_codex() -> int:
    from monika.interfaces.cli.commands.auth_providers import login_codex

    return login_codex()


def _login_antigravity(no_input: bool = False, profile: str = "default") -> int:
    from monika.interfaces.cli.commands.auth_providers import login_antigravity

    return login_antigravity(no_input=no_input, profile=profile)


def logout_provider(provider: Optional[str], profile: str = "default") -> int:
    from monika.interfaces.cli.commands.auth_providers import logout_provider as _logout

    return _logout(provider, profile=profile)
