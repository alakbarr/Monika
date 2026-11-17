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
    from monika.infrastructure.auth import (
        DEFAULT_ANTIGRAVITY_PROXY_URL,
        check_antigravity_bridge_health,
        clear_oauth_accounts,
        delete_oauth_tokens,
        exchange_code_for_token,
        exchange_codex_code,
        find_agy_binary,
        generate_pkce_pair,
        get_antigravity_home,
        get_claude_authorization_url,
        get_claude_credentials_path,
        get_codex_cli_auth_path,
        get_oauth_accounts,
        get_oauth_tokens,
        get_token_expiry_timestamp,
        is_antigravity_installed,
        is_token_expiring,
        poll_codex_authorization,
        probe_agy_cli_auth_status,
        read_claude_code_credentials,
        read_codex_cli_credentials,
        request_codex_device_code,
        save_oauth_tokens,
    )


def _ensure_auth_imported() -> None:
    from monika.interfaces.cli.context import silence_cli_console_logs

    silence_cli_console_logs()
    if "vault" not in globals():
        from monika.core.security.credential_vault import vault

        globals()["vault"] = vault
    import monika.infrastructure.auth as _auth

    for attr in [
        "DEFAULT_ANTIGRAVITY_PROXY_URL",
        "check_antigravity_bridge_health",
        "clear_oauth_accounts",
        "delete_oauth_tokens",
        "exchange_code_for_token",
        "exchange_codex_code",
        "find_agy_binary",
        "generate_pkce_pair",
        "get_antigravity_home",
        "get_claude_authorization_url",
        "get_claude_credentials_path",
        "get_codex_cli_auth_path",
        "get_oauth_accounts",
        "get_oauth_tokens",
        "get_token_expiry_timestamp",
        "is_antigravity_installed",
        "is_token_expiring",
        "poll_codex_authorization",
        "probe_agy_cli_auth_status",
        "read_claude_code_credentials",
        "read_codex_cli_credentials",
        "request_codex_device_code",
        "save_oauth_tokens",
    ]:
        if hasattr(_auth, attr) and attr not in globals():
            globals()[attr] = getattr(_auth, attr)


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
        return login_provider(provider, api_key=api_key, no_input=no_input)
    if action == "logout":
        provider = getattr(args, "provider", None)
        return logout_provider(provider)

    console.print(f"{stamp_err('ERROR')} Unknown auth action: {action}")
    return 1


def show_auth_status() -> int:
    """Display comprehensive status table for all supported subscription & OAuth providers."""
    _ensure_auth_imported()
    from monika.interfaces.cli.context import silence_cli_console_logs

    silence_cli_console_logs()
    logging.getLogger("monika.infrastructure.database.db").setLevel(logging.WARNING)
    console.print(f"\n[bold {BRASS}]=== MONIKA SUBSCRIPTION & OAUTH PROVIDERS STATUS ===[/]\n")

    table = Table(show_header=True, header_style=f"bold {CYAN}", box=get_ledger_box())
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

    # 2. OpenCode Go ($10/mo Multi-Model)
    opencode_key = vault.get_secret("OPENCODE_API_KEY") or os.getenv("OPENCODE_API_KEY")
    oc_oauth = get_oauth_tokens("opencode")
    if opencode_key or (isinstance(oc_oauth, dict) and oc_oauth.get("api_key")):
        oc_status = f"[{GREEN}]ACTIVE (Configured)[/]"
        oc_expiry = f"[{MUTED}]Subscription API Key[/]"
        oc_detail = f"[{MUTED}]OpenCode Go / Zen API[/]"
    else:
        oc_status = f"[{YELLOW}]NOT CONFIGURED[/]"
        oc_expiry = "—"
        oc_detail = "Run 'monika auth login opencode'"
    table.add_row("OpenCode Go", "OpenCode Go / Zen ($10)", oc_status, oc_expiry, oc_detail)

    # 3. Google Antigravity (Official ACP CLI)
    legacy_accounts = get_oauth_accounts("antigravity")
    legacy_rec = get_oauth_tokens("antigravity")
    health = check_antigravity_bridge_health(timeout=0.6)
    installed = is_antigravity_installed()
    agy_bin = find_agy_binary()
    legacy_note = (
        " [WARN: purge legacy vault tokens via 'monika auth logout antigravity']"
        if (legacy_accounts or legacy_rec)
        else ""
    )
    if health.get("running") and health.get("authenticated"):
        tier_txt = health.get("tier") or "ACP Connected"
        agy_status = f"[{GREEN}]ONLINE ({tier_txt})[/]"
        agy_expiry = f"[{GREEN}]Official CLI Session[/]"
        agy_detail = f"[{GREEN}]{health.get('proxy_url') or DEFAULT_ANTIGRAVITY_PROXY_URL}[/]{legacy_note}"
    elif installed:
        cli_probe = probe_agy_cli_auth_status(timeout=8.0)
        if cli_probe.get("authenticated"):
            tier_txt = cli_probe.get("tier") or "Authenticated"
            agy_status = f"[{GREEN}]AUTHENTICATED ({tier_txt})[/]"
            agy_expiry = f"[{GREEN}]Official CLI Session[/]"
            agy_detail = f"[{MUTED}]Bridge idle (auto-starts on run); CLI: {agy_bin}[/]{legacy_note}"
        else:
            agy_status = f"[{YELLOW}]READY TO LOGIN[/]"
            agy_expiry = f"[{MUTED}]{agy_bin or get_antigravity_home()}[/]"
            agy_detail = f"Run 'monika auth login antigravity' or 'agy acp --login'{legacy_note}"
    else:
        agy_status = f"[{MUTED}]NOT INSTALLED[/]"
        agy_expiry = "—"
        agy_detail = f"Install Antigravity CLI ('agy') & run 'agy acp --login'{legacy_note}"
    table.add_row("Antigravity", "Official ACP CLI (agy)", agy_status, agy_expiry, agy_detail)

    # 4. Claude (Anthropic OAuth)
    claude_rec = get_oauth_tokens("anthropic")
    cli_creds = read_claude_code_credentials()
    api_key = vault.get_secret("ANTHROPIC_API_KEY")

    if claude_rec and claude_rec.get("access_token"):
        exp_ts = get_token_expiry_timestamp(claude_rec)
        if is_token_expiring(claude_rec):
            c_status = f"[{YELLOW}]EXPIRING / REFRESHABLE[/]"
        else:
            c_status = f"[{GREEN}]ACTIVE (OAuth Token)[/]"
        c_expiry = _format_expiry(exp_ts)
        c_detail = f"Source: {claude_rec.get('source', 'oauth')}"
    elif cli_creds:
        c_status = f"[{CYAN}]READY TO ADOPT[/]"
        c_expiry = f"[{MUTED}]Claude Code CLI Found[/]"
        c_detail = "Run 'monika auth login claude'"
    elif api_key:
        c_status = f"[{GREEN}]ACTIVE (API Key)[/]"
        c_expiry = f"[{MUTED}]Permanent API Key[/]"
        c_detail = "ANTHROPIC_API_KEY configured"
    else:
        c_status = f"[{YELLOW}]NOT CONFIGURED[/]"
        c_expiry = "—"
        c_detail = "Run 'monika auth login claude'"
    table.add_row("Claude", "Claude Code OAuth / API", c_status, c_expiry, c_detail)

    # 5. ChatGPT (OpenAI Codex)
    codex_rec = get_oauth_tokens("codex")
    codex_cli = read_codex_cli_credentials()
    if codex_rec and codex_rec.get("access_token"):
        exp_ts = get_token_expiry_timestamp(codex_rec)
        if is_token_expiring(codex_rec):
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
        return _login_claude()
    elif p in ("codex", "chatgpt", "openai"):
        return _login_codex()
    elif p in ("antigravity", "agy"):
        return _login_antigravity(no_input=no_input)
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
    """Verify local Claude CLI installation and session credentials for claude_agent."""
    import shutil
    import subprocess
    from pathlib import Path

    console.print(f"\n[bold {BRASS}]=== CLAUDE AGENT CLI (PRO/MAX/ULTRA) VERIFICATION ===[/]\n")
    cli_bin = os.getenv("OPENCODE_CLAUDE_PATH") or os.getenv("CLAUDE_CLI_PATH") or shutil.which("claude")
    if not cli_bin:
        console.print(f"{stamp_err('MISSING')} 'claude' CLI binary not found on PATH or CLAUDE_CLI_PATH.")
        console.print(f"  [{MUTED}]Install Claude Code CLI (>=2.1.248) and run 'claude auth login'.[/]")
        return 1
    try:
        res = subprocess.run(
            [cli_bin, "--version"], capture_output=True, text=True, timeout=3.0, stdin=subprocess.DEVNULL
        )
        if res.returncode != 0:
            console.print(f"{stamp_err('FAILED')} '{cli_bin} --version' exited with code {res.returncode}.")
            return 1
        creds_path = Path(get_claude_credentials_path())
        if not creds_path.exists():
            console.print(
                f"{stamp_warn('UNAUTHENTICATED')} CLI found ({res.stdout.strip()}), but {creds_path} is missing."
            )
            console.print(f"  [{MUTED}]Run 'claude auth login' in your terminal first.[/]")
            return 1
        console.print(
            f"{stamp_ok('READY')} Claude CLI ({res.stdout.strip()}) and credentials detected at {creds_path}\n"
        )
        return 0
    except Exception as exc:
        console.print(f"{stamp_err('ERROR')} Failed checking Claude CLI: {exc}")
        return 1


def _login_opencode(api_key: Optional[str] = None, no_input: bool = False) -> int:
    """Interactive or non-interactive login for OpenCode Go/Zen subscription."""
    console.print(f"\n[bold {BRASS}]=== OPENCODE GO / ZEN SUBSCRIPTION AUTHENTICATION ===[/]\n")
    console.print(f"  [{MUTED}]Obtain your API Key from your OpenCode Console at https://opencode.ai[/]")
    console.print(
        f"  [{MUTED}]Supported models: DeepSeek V4, GLM-5.3, Kimi K3, GPT-6 Luna, Claude Haiku 5.5, Gemini 4 Argon[/]\n"
    )

    if api_key is not None:
        key = api_key.strip()
    elif no_input:
        console.print(f"{stamp_err('ABORTED')} --api-key is required when --no-input is set.")
        return 1
    else:
        key = getpass.getpass("Enter your OpenCode API Key (oc_sk_...): ").strip()
    if not key:
        console.print(f"{stamp_err('ABORTED')} No API key entered.")
        return 1

    # Validate against models endpoint
    console.print(f"{stamp_info('VERIFYING')} Testing connection to OpenCode API...")
    req = urllib.request.Request(
        "https://opencode.ai/inference/go/openai/v1/models",
        headers={
            "Authorization": f"Bearer {key}",
            "Accept": "application/json",
            "User-Agent": "Monika-TradingAgent/1.0",
        },
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            if resp.status == 200:
                vault.set_secret("OPENCODE_API_KEY", key, persist_to_os=True)
                save_oauth_tokens("opencode", {"api_key": key, "source": "opencode_go_subscription"})
                console.print(f"{stamp_ok('SUCCESS')} OpenCode Go credentials saved and verified successfully!\n")
                return 0
    except urllib.error.HTTPError as err:
        console.print(f"{stamp_err('VALIDATION FAILED')} OpenCode returned HTTP {err.code}: {err.reason}")
        if no_input or not sys.stdin or not sys.stdin.isatty():
            return 1
        ans = input("Save key anyway without online verification? [y/N]: ").strip().lower()
        if ans in ("y", "yes"):
            vault.set_secret("OPENCODE_API_KEY", key, persist_to_os=True)
            save_oauth_tokens("opencode", {"api_key": key, "source": "opencode_go_subscription"})
            console.print(f"{stamp_ok('SAVED')} Key saved to CredentialVault.\n")
            return 0
        return 1
    except Exception as exc:
        console.print(f"{stamp_err('CONNECTION FAILED')} Could not connect to OpenCode: {exc}")
        if no_input or not sys.stdin or not sys.stdin.isatty():
            return 1
        ans = input("Save key anyway without online verification? [y/N]: ").strip().lower()
        if ans in ("y", "yes"):
            vault.set_secret("OPENCODE_API_KEY", key, persist_to_os=True)
            save_oauth_tokens("opencode", {"api_key": key, "source": "opencode_go_subscription"})
            console.print(f"{stamp_ok('SAVED')} Key saved to CredentialVault.\n")
            return 0
        return 1

    return 0


def _login_zai() -> int:
    """Interactive login for Z.AI / GLM Coding Plan."""
    console.print(f"\n[bold {BRASS}]=== Z.AI / GLM CODING PLAN AUTHENTICATION ===[/]\n")
    console.print(f"  [{MUTED}]You can obtain an API key from https://z.ai/subscribe or https://open.bigmodel.cn[/]")

    key = getpass.getpass("Enter your Z.AI / GLM API Key: ").strip()
    if not key:
        console.print(f"{stamp_err('ABORTED')} No API key entered.")
        return 1

    # Validate against models endpoint
    console.print(f"{stamp_info('VERIFYING')} Testing connection to Z.AI PaaS API...")
    req = urllib.request.Request(
        "https://api.z.ai/api/paas/v4/models",
        headers={"Authorization": f"Bearer {key}", "Accept": "application/json", "User-Agent": "Monika/1.0"},
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            if resp.status == 200:
                vault.set_secret("ZAI_API_KEY", key, persist_to_os=True)
                save_oauth_tokens("zai", {"api_key": key, "source": "manual_login"})
                console.print(f"{stamp_ok('SUCCESS')} Z.AI / GLM credentials saved and verified successfully!\n")
                return 0
    except urllib.error.HTTPError as err:
        console.print(f"{stamp_err('VALIDATION FAILED')} Z.AI returned HTTP {err.code}: {err.reason}")
        return 1
    except Exception as exc:
        console.print(f"{stamp_err('CONNECTION FAILED')} Could not connect to Z.AI: {exc}")
        return 1

    return 0


def _login_claude() -> int:
    """Interactive login for Claude Code OAuth / Anthropic PKCE."""
    console.print(f"\n[bold {BRASS}]=== CLAUDE CODE OAUTH AUTHENTICATION ===[/]\n")

    # Step 1: Check for existing Claude Code credentials
    cli_creds = read_claude_code_credentials()
    if cli_creds:
        creds_file = get_claude_credentials_path()
        console.print(f"  [{GREEN}]Found existing Claude Code CLI session[/] at: {creds_file}")
        ans = input("  Adopt these credentials into Monika? [Y/n]: ").strip().lower()
        if ans in ("", "y", "yes"):
            save_oauth_tokens("anthropic", cli_creds)
            console.print(f"{stamp_ok('SUCCESS')} Successfully adopted Claude Code credentials into Monika!\n")
            return 0

    # Step 2: PKCE browser login flow
    console.print(f"  [{MUTED}]Starting browser authorization flow...[/]")
    verifier, challenge = generate_pkce_pair()
    expected_state = secrets.token_urlsafe(24)
    auth_url = get_claude_authorization_url(challenge, state=expected_state)

    console.print("\n  1. Open this URL in your browser to sign in with Anthropic:")
    console.print(f"     [bold {CYAN}]{auth_url}[/]\n")
    console.print("  2. After signing in, you will be redirected to a callback page.")
    console.print("     Copy the full redirect URL or the 'code' parameter value.\n")

    code_or_url = input("Paste the authorization code or redirect URL here: ").strip()
    if not code_or_url:
        console.print(f"{stamp_err('ABORTED')} No authorization code provided.")
        return 1

    # Extract code and verify PKCE state if full URL or code#state was pasted
    code = code_or_url
    if "code=" in code_or_url:
        parsed = urllib.parse.urlparse(code_or_url)
        params = urllib.parse.parse_qs(parsed.query)
        frag_params = urllib.parse.parse_qs(parsed.fragment)
        returned_state = params.get("state", [None])[0] or frag_params.get("state", [None])[0]
        if returned_state is None or not secrets.compare_digest(returned_state, expected_state):
            console.print(f"{stamp_err('ABORTED')} OAuth PKCE state missing or mismatch.")
            return 1
        code = params.get("code", [code_or_url])[0]
    elif "#" in code_or_url:
        raw_code, _, returned_state = code_or_url.partition("#")
        if not returned_state or not secrets.compare_digest(returned_state.strip(), expected_state):
            console.print(f"{stamp_err('ABORTED')} OAuth PKCE state mismatch.")
            return 1
        code = raw_code.strip()

    console.print(f"{stamp_info('EXCHANGING')} Swapping code for access tokens...")
    tokens = exchange_code_for_token(code, verifier)
    if tokens and tokens.get("access_token"):
        console.print(f"{stamp_ok('SUCCESS')} Successfully authenticated with Claude Code OAuth!\n")
        return 0

    console.print(f"{stamp_err('FAILED')} Token exchange failed. Please verify the code and try again.")
    return 1


def _login_codex() -> int:
    """Interactive login for ChatGPT subscription via OpenAI Codex Device Code flow."""
    console.print(f"\n[bold {BRASS}]=== CHATGPT / OPENAI CODEX DEVICE CODE AUTHENTICATION ===[/]\n")

    # Step 1: Check existing ~/.codex/auth.json
    cli_creds = read_codex_cli_credentials()
    if cli_creds:
        auth_file = get_codex_cli_auth_path()
        console.print(f"  [{GREEN}]Found existing OpenAI Codex CLI credentials[/] at: {auth_file}")
        ans = input("  Adopt these credentials into Monika? [Y/n]: ").strip().lower()
        if ans in ("", "y", "yes"):
            save_oauth_tokens("codex", cli_creds)
            console.print(f"{stamp_ok('SUCCESS')} Successfully adopted Codex CLI credentials into Monika!\n")
            return 0

    # Step 2: Device Code Request
    console.print(f"{stamp_info('CONNECTING')} Requesting user code from OpenAI...")
    try:
        device_data = request_codex_device_code()
    except Exception as exc:
        console.print(f"{stamp_err('ERROR')} Failed to request device code from OpenAI: {exc}")
        return 1

    user_code = str(device_data.get("user_code") or "").strip()
    device_auth_id = str(device_data.get("device_auth_id") or "").strip()
    poll_interval = int(device_data.get("interval", 5))

    if not user_code or not device_auth_id:
        console.print(f"{stamp_err('ERROR')} Incomplete device auth response received from OpenAI.")
        return 1

    console.print("\n  [bold]Follow these steps to link your ChatGPT Plus/Pro account:[/]")
    console.print(f"  1. Open this URL in your browser: [bold {CYAN}]https://auth.openai.com/codex/device[/]")
    console.print(f"  2. Enter this code: [bold {GREEN}]{user_code}[/]\n")
    console.print(f"  [{MUTED}]Waiting for authorization in browser... (Press Ctrl+C to cancel)[/]")

    try:
        code_resp = poll_codex_authorization(device_auth_id, user_code, poll_interval=poll_interval)
        console.print(f"{stamp_info('EXCHANGING')} Exchanging authorization for tokens...")
        token_record = exchange_codex_code(code_resp)
        if token_record and token_record.get("access_token"):
            console.print(f"{stamp_ok('SUCCESS')} Successfully linked ChatGPT / Codex subscription!\n")
            return 0
    except KeyboardInterrupt:
        console.print(f"\n{stamp_warn('CANCELLED')} Login cancelled by user.")
        return 130
    except Exception as exc:
        console.print(f"{stamp_err('FAILED')} Device login failed: {exc}")
        return 1

    return 1


def _login_antigravity(no_input: bool = False) -> int:
    """Authenticate Google Antigravity via official `agy acp --login` CLI (zero OAuth spoofing)."""
    console.print(f"\n[bold {BRASS}]=== GOOGLE ANTIGRAVITY OFFICIAL ACP CLI AUTHENTICATION ===[/]\n")

    legacy_accounts = get_oauth_accounts("antigravity")
    legacy_token = get_oauth_tokens("antigravity")
    if legacy_accounts or legacy_token:
        clear_oauth_accounts("antigravity")
        delete_oauth_tokens("antigravity")
        console.print(
            f"{stamp_info('CLEANUP')} Purged deprecated legacy Antigravity OAuth tokens from vault for account safety."
        )

    agy_bin = find_agy_binary()
    if not agy_bin:
        console.print(f"{stamp_err('MISSING')} Official Antigravity CLI (`agy`) binary was not found.")
        console.print(
            f"  [{MUTED}]Install Google Antigravity CLI and ensure `agy` is on PATH or set ANTIGRAVITY_CLI_PATH.[/]\n"
        )
        return 1

    console.print(f"{stamp_ok('DETECTED')} Antigravity CLI binary: [bold {CYAN}]{agy_bin}[/]")
    health = check_antigravity_bridge_health(timeout=0.6)
    if health.get("healthy") and health.get("authenticated"):
        console.print(
            f"{stamp_ok('ACTIVE')} Official ACP bridge session is already authenticated (tier={health.get('tier')}).\n"
        )
        return 0

    cli_probe = probe_agy_cli_auth_status(timeout=8.0)
    if cli_probe.get("authenticated"):
        console.print(
            f"{stamp_ok('ACTIVE')} Official Antigravity CLI session is already authenticated "
            f"(tier={cli_probe.get('tier')}). Bridge will auto-start when Monika runs.\n"
        )
        return 0

    if no_input:
        console.print(
            f"{stamp_err('REQUIRED')} `--no-input` passed and Antigravity ACP bridge is not yet authenticated."
        )
        console.print(f"  [{MUTED}]Run interactively without `--no-input`: agy acp --login[/]\n")
        return 1

    console.print(f"  [{MUTED}]Launching official interactive sign-in: `{agy_bin} acp --login`...[/]\n")
    try:
        proc = subprocess.run([str(agy_bin), "acp", "--login"], check=False)
    except OSError as exc:
        console.print(f"{stamp_err('FAILED')} Could not launch `{agy_bin} acp --login`: {exc}\n")
        return 1

    if proc.returncode == 0:
        console.print(
            f"\n{stamp_ok('SUCCESS')} Official Antigravity CLI sign-in completed. Start Monika or run 'monika auth status'.\n"
        )
        return 0

    console.print(f"\n{stamp_err('FAILED')} `{agy_bin} acp --login` exited with code {proc.returncode}.\n")
    return 1


def logout_provider(provider: Optional[str]) -> int:
    """Remove OAuth tokens or purge legacy Antigravity vault records for a provider."""
    _ensure_auth_imported()
    if not provider:
        console.print(
            f"{stamp_err('ERROR')} Please specify a provider to logout: zai, opencode, antigravity, claude, codex"
        )
        return 1

    p = provider.strip().lower()
    mapping = {
        "zai": "zai",
        "glm": "zai",
        "opencode": "opencode",
        "opencode_go": "opencode",
        "opencode-go": "opencode",
        "claude": "anthropic",
        "anthropic": "anthropic",
        "codex": "codex",
        "chatgpt": "codex",
        "antigravity": "antigravity",
        "agy": "antigravity",
    }
    if p in ("claude_agent", "claude-agent", "ca"):
        console.print(
            f"{stamp_info('INFO')} Claude Agent SDK uses the external `claude` CLI session. "
            "Run `claude auth logout` to sign out."
        )
        return 0
    if p == "gemini":
        console.print(
            f"{stamp_info('INFO')} Gemini API keys (`GEMINI_API_KEY` / `GEMINI_API_KEYS`) are managed in `.env` / vault, "
            "not via Antigravity CLI logout."
        )
        return 0

    target = mapping.get(p)
    if not target:
        console.print(
            f"{stamp_err('ERROR')} Unknown provider '{provider}'. Choose from: zai, opencode, antigravity, claude, codex"
        )
        return 1

    if target == "antigravity":
        clear_oauth_accounts("antigravity")
        delete_oauth_tokens("antigravity")
        console.print(
            f"{stamp_ok('SUCCESS')} Purged any legacy Antigravity vault OAuth records. "
            "If you also want to sign out the OS Antigravity desktop/CLI session, sign out via the Antigravity app."
        )
        return 0

    # Delete from vault and oauth_store for other providers
    delete_oauth_tokens(target)
    if target == "zai":
        vault.delete_secret("ZAI_API_KEY")
    elif target == "opencode":
        vault.delete_secret("OPENCODE_API_KEY")

    console.print(f"{stamp_ok('SUCCESS')} Successfully logged out from {provider}. Credentials cleared from vault.\n")
    return 0
