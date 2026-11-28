"""
Provider-Specific Login & Logout Flows for Monika Auth CLI.
Delegates module lookups to `auth_ctrl` so test monkeypatches stay intact.
"""

from __future__ import annotations

import getpass
import os
import shutil
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Optional

from monika.interfaces.cli.theme import BRASS, MUTED, stamp_err, stamp_info, stamp_ok, stamp_warn


def _ctrl() -> Any:
    import importlib

    return importlib.import_module("monika.interfaces.cli.commands.auth_ctrl")


def login_claude_agent() -> int:
    """Verify local Claude CLI installation and session credentials for claude_agent."""
    c = _ctrl()
    console = c.console
    console.print(f"\n[bold {BRASS}]=== CLAUDE AGENT CLI (PRO/MAX/ULTRA) VERIFICATION ===[/]\n")
    cli_bin = os.getenv("OPENCODE_CLAUDE_PATH") or os.getenv("CLAUDE_CLI_PATH") or shutil.which("claude")
    if not cli_bin:
        console.print(f"{stamp_err('MISSING')} 'claude' CLI binary not found on PATH or CLAUDE_CLI_PATH.")
        console.print(f"  [{MUTED}]Install Claude Code CLI (>=2.1.248) and run 'claude auth login'.[/]")
        return 1
    try:
        res = c.subprocess.run(
            [cli_bin, "--version"], capture_output=True, text=True, timeout=3.0, stdin=c.subprocess.DEVNULL
        )
        if res.returncode != 0:
            console.print(f"{stamp_err('FAILED')} '{cli_bin} --version' exited with code {res.returncode}.")
            return 1
        creds_path = Path.home() / ".claude" / ".credentials.json"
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


def login_opencode(api_key: Optional[str] = None, no_input: bool = False) -> int:
    """Interactive or non-interactive login for OpenCode Go/Zen subscription."""
    c = _ctrl()
    console = c.console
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

    console.print(f"{stamp_info('VERIFYING')} Testing connection to OpenCode API...")
    base_headers = {
        "Authorization": f"Bearer {key}",
        "Accept": "application/json",
        "User-Agent": "Monika-TradingAgent/1.0",
    }
    req = urllib.request.Request(
        "https://opencode.ai/inference/go/v1/usage",
        headers=base_headers,
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            if resp.status == 200:
                c.vault.set_secret("OPENCODE_API_KEY", key, persist_to_os=True)
                c.save_oauth_tokens("opencode", {"api_key": key, "source": "opencode_go_subscription"})
                console.print(f"{stamp_ok('SUCCESS')} OpenCode Go credentials saved and verified successfully!\n")
                return 0
    except urllib.error.HTTPError as err:
        if err.code == 403:
            console_req = urllib.request.Request(
                "https://opencode.ai/console/api/v1/models",
                headers=base_headers,
                method="GET",
            )
            try:
                with urllib.request.urlopen(console_req, timeout=10) as c_resp:
                    if c_resp.status == 200:
                        c.vault.set_secret("OPENCODE_API_KEY", key, persist_to_os=True)
                        c.save_oauth_tokens("opencode", {"api_key": key, "source": "opencode_console_payg"})
                        console.print(
                            f"{stamp_ok('SUCCESS')} OpenCode Console pay-as-you-go credentials saved and verified!\n"
                        )
                        return 0
            except Exception as console_exc:
                console.print(f"{stamp_err('VALIDATION FAILED')} OpenCode Console check failed: {console_exc}")
        else:
            console.print(f"{stamp_err('VALIDATION FAILED')} OpenCode returned HTTP {err.code}: {err.reason}")
        if no_input or not sys.stdin or not sys.stdin.isatty():
            return 1
        ans = input("Save key anyway without online verification? [y/N]: ").strip().lower()
        if ans in ("y", "yes"):
            c.vault.set_secret("OPENCODE_API_KEY", key, persist_to_os=True)
            c.save_oauth_tokens("opencode", {"api_key": key, "source": "opencode_go_subscription"})
            console.print(f"{stamp_ok('SAVED')} Key saved to CredentialVault.\n")
            return 0
        return 1
    except Exception as exc:
        console.print(f"{stamp_err('CONNECTION FAILED')} Could not connect to OpenCode: {exc}")
        if no_input or not sys.stdin or not sys.stdin.isatty():
            return 1
        ans = input("Save key anyway without online verification? [y/N]: ").strip().lower()
        if ans in ("y", "yes"):
            c.vault.set_secret("OPENCODE_API_KEY", key, persist_to_os=True)
            c.save_oauth_tokens("opencode", {"api_key": key, "source": "opencode_go_subscription"})
            console.print(f"{stamp_ok('SAVED')} Key saved to CredentialVault.\n")
            return 0
        return 1

    return 0


def login_zai() -> int:
    """Interactive login for Z.AI / GLM Coding Plan."""
    c = _ctrl()
    console = c.console
    console.print(f"\n[bold {BRASS}]=== Z.AI / GLM CODING PLAN AUTHENTICATION ===[/]\n")
    console.print(f"  [{MUTED}]You can obtain an API key from https://z.ai/subscribe or https://open.bigmodel.cn[/]")

    key = getpass.getpass("Enter your Z.AI / GLM API Key: ").strip()
    if not key:
        console.print(f"{stamp_err('ABORTED')} No API key entered.")
        return 1

    console.print(f"{stamp_info('VERIFYING')} Testing connection to Z.AI PaaS API...")
    req = urllib.request.Request(
        "https://api.z.ai/api/paas/v4/models",
        headers={"Authorization": f"Bearer {key}", "Accept": "application/json", "User-Agent": "Monika/1.0"},
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            if resp.status == 200:
                c.vault.set_secret("ZAI_API_KEY", key, persist_to_os=True)
                c.save_oauth_tokens("zai", {"api_key": key, "source": "manual_login"})
                console.print(f"{stamp_ok('SUCCESS')} Z.AI / GLM credentials saved and verified successfully!\n")
                return 0
    except urllib.error.HTTPError as err:
        console.print(f"{stamp_err('VALIDATION FAILED')} Z.AI returned HTTP {err.code}: {err.reason}")
        return 1
    except Exception as exc:
        console.print(f"{stamp_err('CONNECTION FAILED')} Could not connect to Z.AI: {exc}")
        return 1

    return 0


def login_claude(api_key: Optional[str] = None, no_input: bool = False) -> int:
    """Configure official Anthropic API key in CredentialVault."""
    c = _ctrl()
    console = c.console
    console.print(f"\n[bold {BRASS}]=== ANTHROPIC CLAUDE API AUTHENTICATION ===[/]\n")
    console.print(f"  [{MUTED}]Obtain an official Anthropic API Key at https://console.anthropic.com[/]")
    console.print(
        f"  [{MUTED}]For Claude subscription Pro/Max, use official `claude auth login` with `claude_agent`.[/]\n"
    )

    if api_key is not None:
        key = api_key.strip()
    elif no_input:
        console.print(f"{stamp_err('ABORTED')} --api-key is required when --no-input is set.")
        return 1
    else:
        key = getpass.getpass("Enter your Anthropic API Key (sk-ant-...): ").strip()

    if not key:
        console.print(f"{stamp_err('ABORTED')} No API key entered.")
        return 1

    c.vault.set_secret("ANTHROPIC_API_KEY", key, persist_to_os=True)
    c.delete_oauth_tokens("anthropic")
    console.print(f"{stamp_ok('SUCCESS')} Anthropic API key stored in CredentialVault.\n")
    return 0


def login_codex() -> int:
    """Interactive login for ChatGPT subscription via OpenAI Codex Device Code flow."""
    c = _ctrl()
    console = c.console
    console.print(f"\n[bold {BRASS}]=== CHATGPT / OPENAI CODEX DEVICE CODE AUTHENTICATION ===[/]\n")

    cli_creds = c.read_codex_cli_credentials()
    if cli_creds:
        auth_file = c.get_codex_cli_auth_path()
        console.print(f"  [{c.GREEN}]Found existing OpenAI Codex CLI credentials[/] at: {auth_file}")
        ans = input("  Adopt these credentials into Monika? [Y/n]: ").strip().lower()
        if ans in ("", "y", "yes"):
            c.save_oauth_tokens("codex", cli_creds)
            console.print(f"{stamp_ok('SUCCESS')} Successfully adopted Codex CLI credentials into Monika!\n")
            return 0

    console.print(f"{stamp_info('CONNECTING')} Requesting user code from OpenAI...")
    try:
        device_data = c.request_codex_device_code()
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
    console.print(f"  1. Open this URL in your browser: [bold {c.CYAN}]https://auth.openai.com/codex/device[/]")
    console.print(f"  2. Enter this code: [bold {c.GREEN}]{user_code}[/]\n")
    console.print(f"  [{MUTED}]Waiting for authorization in browser... (Press Ctrl+C to cancel)[/]")

    try:
        code_resp = c.poll_codex_authorization(device_auth_id, user_code, poll_interval=poll_interval)
        console.print(f"{stamp_info('EXCHANGING')} Exchanging authorization for tokens...")
        token_record = c.exchange_codex_code(code_resp)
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


def login_antigravity(no_input: bool = False, profile: str = "default") -> int:
    """Authenticate Google Antigravity via official `agy acp --login` CLI in isolated profile storage."""
    from monika.core.config.antigravity_spec import resolve_configured_antigravity_profiles, validate_profile_id

    c = _ctrl()
    console = c.console
    try:
        pid = validate_profile_id(profile)
    except ValueError as exc:
        console.print(f"{stamp_err('INVALID PROFILE')} {exc}\n")
        return 1

    try:
        from monika.core.config.settings import load_settings

        profiles = resolve_configured_antigravity_profiles(load_settings().get("llm"))
    except Exception:
        profiles = resolve_configured_antigravity_profiles(None)
    spec = profiles.get(pid) or profiles["default"]

    console.print(f"\n[bold {BRASS}]=== GOOGLE ANTIGRAVITY OFFICIAL ACP CLI AUTHENTICATION (profile={pid}) ===[/]\n")

    legacy_accounts = c.get_oauth_accounts("antigravity")
    legacy_token = c.get_oauth_tokens("antigravity")
    if legacy_accounts or legacy_token:
        c.clear_oauth_accounts("antigravity")
        c.delete_oauth_tokens("antigravity")
        console.print(
            f"{stamp_info('CLEANUP')} Purged deprecated legacy Antigravity OAuth tokens from vault for account safety."
        )

    agy_bin = c.find_agy_binary()
    if not agy_bin:
        console.print(f"{stamp_err('MISSING')} Official Antigravity CLI (`agy`) binary was not found.")
        console.print(
            f"  [{MUTED}]Install Google Antigravity CLI and ensure `agy` is on PATH or set ANTIGRAVITY_CLI_PATH.[/]\n"
        )
        return 1

    console.print(f"{stamp_ok('DETECTED')} Antigravity CLI binary: [bold {c.CYAN}]{agy_bin}[/]")
    if spec.auth_method == "oauth-personal":
        other_personal = [
            other_pid
            for other_pid, other_spec in profiles.items()
            if other_pid != pid
            and other_spec.auth_method == "oauth-personal"
            and (c.resolve_profile_paths(other_pid).app_data_dir / "antigravity-oauth-token").is_file()
        ]
        if other_personal:
            console.print(
                f"{stamp_warn('TOS NOTICE')} Another personal Google profile is already authenticated "
                f"({', '.join(other_personal)}). Automated quota rotation across personal accounts is prohibited."
            )

    paths = c.resolve_profile_paths(pid)
    with c.cross_process_auth_lock(paths.lock_name):
        health = c.check_antigravity_bridge_health(timeout=0.6)
        live_profiles = health.get("profiles") if isinstance(health.get("profiles"), dict) else {}
        live = live_profiles.get(pid) if isinstance(live_profiles.get(pid), dict) else None
        if live and live.get("authenticated"):
            console.print(
                f"{stamp_ok('ACTIVE')} Official ACP bridge session is already authenticated (profile={pid}, tier={live.get('tier')}).\n"
            )
            return 0
        if pid == "default" and (health.get("running") or health.get("healthy")) and health.get("authenticated"):
            console.print(
                f"{stamp_ok('ACTIVE')} Official ACP bridge session is already authenticated (tier={health.get('tier')}).\n"
            )
            return 0

        cli_probe = c.probe_agy_cli_auth_status(timeout=8.0, profile=spec, profile_id=pid)
        if cli_probe.get("authenticated"):
            console.print(
                f"{stamp_ok('ACTIVE')} Official Antigravity CLI session is already authenticated "
                f"(profile={pid}, tier={cli_probe.get('tier')}). Bridge will auto-start when Monika runs.\n"
            )
            return 0

        if spec.auth_method in ("gemini-api-key", "agent-platform"):
            console.print(
                f"{stamp_err('FAILED')} Profile '{pid}' ({spec.auth_method}) verification failed: {cli_probe.get('message')}\n"
            )
            return 1

        if no_input:
            console.print(
                f"{stamp_err('REQUIRED')} `--no-input` passed and Antigravity profile '{pid}' is not yet authenticated."
            )
            console.print(
                f"  [{MUTED}]Run interactively without `--no-input`: monika auth login antigravity --profile {pid}[/]\n"
            )
            return 1

        c.ensure_isolated_profile_dir(spec, paths)
        login_tmp = paths.runtime_temp_root / "cli-login"
        login_env = c.prepare_profile_environment(spec, paths, login_tmp, for_cli_login=True)
        console.print(f"  [{MUTED}]Launching isolated sign-in for profile '{pid}'...[/]\n")
        try:
            proc = c.subprocess.run(
                [
                    str(agy_bin),
                    "acp",
                    "--gemini-dir",
                    str(paths.profile_root),
                    "--app-data-dir",
                    paths.app_data_dir_name,
                    "--login",
                ],
                env=login_env,
                check=False,
            )
        except OSError as exc:
            console.print(f"{stamp_err('FAILED')} Could not launch `{agy_bin} acp --login`: {exc}\n")
            return 1

        if proc.returncode == 0:
            console.print(
                f"\n{stamp_ok('SUCCESS')} Isolated Antigravity sign-in completed for profile '{pid}'. "
                "Host OS keyring was not modified.\n"
            )
            return 0

        console.print(f"\n{stamp_err('FAILED')} `{agy_bin} acp --login` exited with code {proc.returncode}.\n")
        return 1


def logout_provider(provider: Optional[str], profile: str = "default") -> int:
    """Remove OAuth tokens or purge legacy Antigravity vault records for a provider."""
    c = _ctrl()
    c._ensure_auth_imported()
    console = c.console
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
        from monika.core.config.antigravity_spec import validate_profile_id

        try:
            pid = validate_profile_id(profile)
        except ValueError as exc:
            console.print(f"{stamp_err('INVALID PROFILE')} {exc}\n")
            return 1
        paths = c.resolve_profile_paths(pid)
        with c.cross_process_auth_lock(paths.lock_name):
            if pid == "default":
                c.clear_oauth_accounts("antigravity")
                c.delete_oauth_tokens("antigravity")
            c.clear_isolated_profile_tokens(paths)
        console.print(
            f"{stamp_ok('SUCCESS')} Logged out isolated Antigravity profile '{pid}'. "
            "Host OS Antigravity IDE/CLI keyring was not modified."
        )
        return 0

    c.delete_oauth_tokens(target)
    if target == "zai":
        c.vault.delete_secret("ZAI_API_KEY")
    elif target == "opencode":
        c.vault.delete_secret("OPENCODE_API_KEY")
    elif target == "anthropic":
        c.vault.delete_secret("ANTHROPIC_API_KEY")

    console.print(f"{stamp_ok('SUCCESS')} Successfully logged out from {provider}. Credentials cleared from vault.\n")
    return 0
