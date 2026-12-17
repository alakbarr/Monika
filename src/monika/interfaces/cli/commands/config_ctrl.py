# ==============================================================================
# File: interfaces/cli/commands/config_ctrl.py
# ==============================================================================

"""
Configuration and Onboarding Commands for Monika.
Handles config show, set, get, unset, edit, and onboarding wizard.
"""

import argparse
import asyncio
import logging
import os
import sys
from typing import TYPE_CHECKING, Any, Dict, List, Optional

import aiohttp

from monika.interfaces.cli.theme import (
    BRASS,
    PHOSPHOR_AMBER,
    stamp_err,
    stamp_info,
    stamp_ok,
    stamp_warn,
)

logger = logging.getLogger("TradingAgent.CLI")

if TYPE_CHECKING:
    from monika.interfaces.cli.context import cli_main


def _ensure_config_imported() -> None:
    if "cli_main" not in globals():
        from monika.interfaces.cli.context import cli_main

        globals()["cli_main"] = cli_main
    from monika.interfaces.cli.context import silence_cli_console_logs

    silence_cli_console_logs()


def __getattr__(name: str) -> Any:
    _ensure_config_imported()
    if name in globals():
        return globals()[name]
    raise AttributeError(f"module '{__name__}' has no attribute '{name}'")


_parent_dir = os.path.dirname(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
)


def _is_sensitive_config_key(key_path: str) -> bool:
    import re

    pattern = re.compile(
        r"(^|[._])("
        r"api_keys?|secret_keys?|secrets?|passwords?|credentials?|passwds?|"
        r"private_keys?|auth_tokens?|access_tokens?|refresh_tokens?|bearer_tokens?|tokens?|"
        r"passphrases?|webhook_urls?|webhooks?|signing_keys?|encryption_keys?|"
        r"database_url|db_url|redis_url|conn_str|connection_string"
        r")($|[._])",
        re.IGNORECASE,
    )
    non_sensitive = {
        "max_tokens",
        "token_limit",
        "max_output_tokens",
        "token_budget",
        "tokens",
        "prompt_tokens",
        "completion_tokens",
        "reasoning_tokens",
        "total_tokens",
        "tokens_per_second",
        "tps",
        "token_coalescing_ms",
        "max_token_budget",
    }
    leaf = key_path.split(".")[-1].lower()
    if leaf in non_sensitive:
        return False
    return bool(pattern.search(key_path))


def _mask_config_secrets(obj: Any, parent_key: str = "") -> Any:
    """Recursively mask sensitive configuration fields before terminal display."""
    if isinstance(obj, dict):
        masked: Dict[str, Any] = {}
        for k, v in obj.items():
            kl = str(k).lower()
            full_key = f"{parent_key}.{kl}" if parent_key else kl
            if _is_sensitive_config_key(full_key):
                if isinstance(v, (dict, list)):
                    masked[k] = _mask_config_secrets(v, full_key)
                else:
                    masked[k] = "********" if v else ""
            else:
                masked[k] = _mask_config_secrets(v, full_key)
        return masked
    if isinstance(obj, list):
        parent_sensitive = bool(parent_key and _is_sensitive_config_key(parent_key))
        return [
            "********"
            if (parent_sensitive and i and not isinstance(i, (dict, list, bool)))
            else _mask_config_secrets(i, parent_key)
            for i in obj
        ]
    return obj


async def _cmd_config_show(args: Any) -> int:
    """Inspect active runtime configuration via API or local fallback."""
    _ensure_config_imported()
    import yaml
    from rich.markup import escape
    from rich.syntax import Syntax

    console = cli_main.get_console()
    section = getattr(args, "section", None)
    is_json = getattr(args, "json", False)
    url = getattr(args, "url", cli_main.DEFAULT_API_URL)
    token = getattr(args, "token", None) or os.getenv("DASHBOARD_API_KEY", "")

    settings = None
    try:
        headers = {"X-API-Key": token} if token else {}
        timeout = aiohttp.ClientTimeout(total=2.0)
        async with aiohttp.ClientSession(headers=headers, timeout=timeout) as sess:
            res = await sess.get(f"{url.rstrip('/')}/api/v1/config/settings")
            if res.status == 200:
                body = await res.json()
                settings = body.get("settings")
    except Exception:
        settings = None

    if settings is None:
        settings = (
            await asyncio.to_thread(cli_main.load_settings, getattr(args, "config", None))
            if getattr(args, "config", None)
            else await asyncio.to_thread(cli_main.load_settings)
        )

    settings = _mask_config_secrets(settings)

    target = settings
    if section:
        parts = section.split(".")
        for p in parts:
            if isinstance(target, dict) and p in target:
                target = target[p]
            else:
                console.print(f"{stamp_err('ERROR')} Configuration path '{escape(section)}' not found.")
                return 1

    if is_json:
        import json as _json

        sys.stdout.write(_json.dumps(target, indent=2, default=str) + "\n")
        return 0

    formatted = yaml.dump(target, default_flow_style=False, sort_keys=False, allow_unicode=True)
    syntax = Syntax(formatted, "yaml", theme="monokai", line_numbers=False)
    console.print(f"[bold {PHOSPHOR_AMBER}]── Configuration: {escape(section or 'Full settings.yaml')} ──[/]")
    console.print(syntax)
    return 0


async def _cmd_config_set(args: Any) -> int:
    """Update configuration parameter via API or local settings.yaml with validation."""
    _ensure_config_imported()
    console = cli_main.get_console()
    assignments = getattr(args, "assignments", [])
    reason = getattr(args, "reason", "Updated via CLI")
    url = getattr(args, "url", cli_main.DEFAULT_API_URL)
    token = getattr(args, "token", None) or os.getenv("DASHBOARD_API_KEY", "")

    if not assignments:
        console.print(f"{stamp_warn('CONFIG')} No configuration parameter specified.")
        return 2

    update_dict: Dict[str, Any] = {}
    for item in assignments:
        if "=" not in item:
            console.print(f"{stamp_err('CONFIG')} Invalid assignment '{item}'. Expected format 'path.to.key=value'.")
            return 2
        key_path, raw_val = item.split("=", 1)
        key_path = key_path.strip()
        raw_val = raw_val.strip()

        val: Any
        if raw_val.lower() == "true":
            val = True
        elif raw_val.lower() == "false":
            val = False
        elif raw_val.lower() in ("none", "null"):
            val = None
        elif raw_val.startswith(("[", "{")) and raw_val.endswith(("]", "}")):
            import json as _json

            try:
                val = _json.loads(raw_val)
            except Exception:
                val = raw_val
        else:
            try:
                if "." in raw_val:
                    val = float(raw_val)
                else:
                    val = int(raw_val)
            except ValueError:
                val = raw_val

        from monika.core.config.key_validator import validate_config_key

        key_err = validate_config_key(key_path)
        if key_err:
            console.print(f"{stamp_err('KEY')} {key_err}")
            return 2

        keys = key_path.split(".")
        cur = update_dict
        for k in keys[:-1]:
            if k not in cur:
                cur[k] = {}
            cur = cur[k]
        cur[keys[-1]] = val

    # Try API first (unless custom local config path is explicitly provided)
    api_success = False
    if not getattr(args, "config", None):
        try:
            headers = {"X-API-Key": token} if token else {}
            timeout = aiohttp.ClientTimeout(total=3.0)
            async with aiohttp.ClientSession(headers=headers, timeout=timeout) as sess:
                res = await sess.put(
                    f"{url.rstrip('/')}/api/v1/config/settings",
                    json={"settings": update_dict, "reason": reason},
                )
                if res.status == 200:
                    console.print(f"{stamp_ok('CONFIG')} Configuration successfully updated via API ({reason}).")
                    api_success = True
                elif res.status == 422:
                    err = await res.json()
                    console.print(f"{stamp_err('VALIDATION')} {err.get('message', 'Invalid value')}")
                    return 1
                elif res.status in (401, 403):
                    console.print(
                        f"{stamp_err('ACCESS')} Permission denied: Updating configuration via API requires Admin role. Check API token."
                    )
                    return 1
                else:
                    err_text = await res.text()
                    console.print(f"{stamp_err('API')} Server returned error ({res.status}): {err_text[:200]}")
                    return 1
        except aiohttp.ClientConnectorError, asyncio.TimeoutError, aiohttp.ClientConnectionError:
            api_success = False
        except Exception as ex:
            if getattr(args, "url", None) and args.url != cli_main.DEFAULT_API_URL:
                console.print(f"{stamp_err('CONNECTION')} Failed to connect to {url}: {ex}")
                return 1
            api_success = False

    if not api_success:
        from monika.application.services.cli_runtime_service import CliRuntimeService
        from monika.core.config.settings import _deep_merge, validate_config

        def _first_existing(cands: tuple[str, ...]) -> Optional[str]:
            for cand in cands:
                if os.path.exists(cand):
                    return cand
            return None

        settings_path = getattr(args, "config", None)
        if not settings_path:
            from monika.core.config.settings import resolve_config_path
            from monika.core.paths import _is_isolated_runtime

            if _is_isolated_runtime():
                settings_path = resolve_config_path()
            else:
                settings_path = await asyncio.to_thread(
                    _first_existing,
                    (
                        os.path.join(_parent_dir, "config", "settings.yaml"),
                        "config/settings.yaml",
                    ),
                )
        if not settings_path:
            from monika.core.config.settings import resolve_config_path

            settings_path = resolve_config_path()

        existing = cli_main.load_settings(settings_path)
        merged = _deep_merge(existing, update_dict)

        try:
            validate_config(merged)
        except Exception as e:
            console.print(f"{stamp_err('VALIDATION')} {e}")
            return 1

        from monika.core.config.atomic_writer import AtomicConfigWriter

        try:
            AtomicConfigWriter.update_in_place(settings_path, update_dict, create_backup=True)
        except Exception as e:
            console.print(f"{stamp_err('CONFIG')} Failed to update configuration: {e}")
            return 1

        try:
            await CliRuntimeService.log_activity(
                "system",
                f"Config updated via CLI: {assignments} ({reason})",
                actor="cli_operator",
            )
        except Exception as exc:
            logger.debug("Runtime config live reload notification skipped: %s", exc)

        console.print(f"{stamp_ok('CONFIG')} Configuration updated and verified in {settings_path}! (Backup created)")
    return 0


async def _cmd_config_get(args: Any) -> int:
    """Retrieve and display a specific configuration value."""
    _ensure_config_imported()
    from rich.markup import escape

    console = cli_main.get_console()
    key_path = getattr(args, "key", "")
    is_raw = getattr(args, "raw", False)
    reveal_secrets = getattr(args, "reveal_secrets", False)
    if not key_path:
        console.print(f"{stamp_warn('CONFIG')} No configuration key specified.")
        return 2

    settings = await asyncio.to_thread(cli_main.load_settings, getattr(args, "config", None))
    parts = key_path.split(".")
    val: Any = settings
    for p in parts:
        if isinstance(val, dict) and p in val:
            val = val[p]
        else:
            console.print(f"{stamp_err('NOT FOUND')} Key '{escape(key_path)}' not found in configuration.")
            return 1

    should_mask = not (is_raw and reveal_secrets)
    if is_raw and not reveal_secrets:
        console.print(
            f"{stamp_warn('SECURITY')} Secret fields remain masked by default; pass --raw --reveal-secrets to display plaintext."
        )
    elif is_raw and reveal_secrets:
        console.print(
            f"{stamp_warn('SECURITY')} Displaying unmasked secret value(s) — ensure terminal output is not recorded."
        )

    if should_mask:
        if _is_sensitive_config_key(key_path):
            if isinstance(val, (dict, list)):
                val = _mask_config_secrets(val, key_path.lower())
            else:
                val = "********" if val else ""
        elif isinstance(val, (dict, list)):
            val = _mask_config_secrets(val, key_path.lower())

    console.print(f"[bold {BRASS}]{escape(key_path)}[/]: {escape(str(val))}")
    return 0


async def _cmd_config_unset(args: Any) -> int:
    """Remove a configuration key from raw settings.yaml without resolving ${VAR} secrets."""
    _ensure_config_imported()
    import yaml
    from rich.markup import escape

    console = cli_main.get_console()
    key_path = getattr(args, "key", "")
    if not key_path:
        console.print(f"{stamp_warn('CONFIG')} No configuration key specified.")
        return 2

    from monika.core.config.atomic_writer import AtomicConfigWriter
    from monika.core.config.settings import resolve_config_path, validate_config

    def _load_yaml_if_exists(path: Any) -> Optional[dict[str, Any]]:
        if not os.path.exists(path):
            return None
        with open(path, "r", encoding="utf-8") as fh:
            return yaml.safe_load(fh) or {}

    settings_path = getattr(args, "config", None) or resolve_config_path()
    raw_settings = await asyncio.to_thread(_load_yaml_if_exists, settings_path)
    if raw_settings is None:
        console.print(f"{stamp_err('NOT FOUND')} Config file not found: {escape(str(settings_path))}")
        return 1

    parts = key_path.split(".")
    cur: Any = raw_settings
    for p in parts[:-1]:
        if isinstance(cur, dict) and p in cur:
            cur = cur[p]
        else:
            console.print(f"{stamp_err('NOT FOUND')} Key '{escape(key_path)}' not found.")
            return 1

    if isinstance(cur, dict) and parts[-1] in cur:
        del cur[parts[-1]]
        try:
            merged_check = await asyncio.to_thread(cli_main.load_settings, settings_path)
            # Apply the unset onto the in-memory merged config for validation only
            m_cur: Any = merged_check
            for p in parts[:-1]:
                if isinstance(m_cur, dict) and p in m_cur:
                    m_cur = m_cur[p]
            if isinstance(m_cur, dict) and parts[-1] in m_cur:
                del m_cur[parts[-1]]
            validate_config(merged_check)
            await asyncio.to_thread(AtomicConfigWriter.write, settings_path, raw_settings, create_backup=True)
            console.print(f"{stamp_ok('CONFIG')} Successfully unset '{escape(key_path)}'.")
            return 0
        except Exception as e:
            console.print(f"{stamp_err('CONFIG')} Failed to unset '{escape(key_path)}': {escape(str(e))}")
            return 1
    else:
        console.print(f"{stamp_err('NOT FOUND')} Key '{escape(key_path)}' not found.")
        return 1


from monika.interfaces.cli.commands.config_editor import _cmd_config_edit


async def _cmd_onboarding(args: Any) -> int:
    """Launch trader onboarding personalization wizard."""
    from monika.interfaces.cli.onboarding_trader import TraderOnboarding

    onboarding = TraderOnboarding()
    await asyncio.to_thread(onboarding.run_interview)
    return 0


async def _cmd_config(args: Any) -> int:
    """Handle config subcommand routing."""
    action = getattr(args, "config_action", None)
    if action == "show":
        return await _cmd_config_show(args)
    elif action == "set":
        return await _cmd_config_set(args)
    elif action == "get":
        return await _cmd_config_get(args)
    elif action == "unset":
        return await _cmd_config_unset(args)
    elif action == "edit":
        return await _cmd_config_edit(args)
    else:
        return await _cmd_config_show(args)
