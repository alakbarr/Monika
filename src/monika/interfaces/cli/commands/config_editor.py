"""
Interactive YAML/Plugin Config Editor for Monika CLI.
"""

from __future__ import annotations

import asyncio
import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Optional

import yaml
from rich.markup import escape

from monika.interfaces.cli.theme import stamp_err, stamp_info, stamp_ok, stamp_warn

_parent_dir = os.path.dirname(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
)


_ALLOWED_EDITORS = frozenset(
    {
        "notepad",
        "notepad++",
        "nano",
        "vim",
        "vi",
        "nvim",
        "emacs",
        "micro",
        "pico",
        "helix",
        "hx",
        "code",
        "code-insiders",
        "subl",
        "gedit",
        "kate",
        "mousepad",
        "leafpad",
    }
)


async def _cmd_config_edit(args: Any) -> int:
    """Open settings.yaml or plugin config in default editor and validate upon close."""
    from monika.core.config.atomic_writer import AtomicConfigWriter
    from monika.core.config.settings import resolve_config_path, validate_config
    from monika.interfaces.cli.context import cli_main, silence_cli_console_logs

    silence_cli_console_logs()
    console = cli_main.get_console()
    plugin_id = getattr(args, "plugin_id", None)

    if plugin_id:
        if not re.fullmatch(r"[a-zA-Z0-9_-]+", str(plugin_id)):
            console.print(f"{stamp_err('SECURITY')} Invalid plugin_id '{escape(str(plugin_id))}'.")
            return 2
        target_dir = Path(_parent_dir) / "config" / "plugins"
        target_dir.mkdir(parents=True, exist_ok=True)
        resolved_target = (target_dir / f"{plugin_id}.yaml").resolve()
        if not resolved_target.is_relative_to(target_dir.resolve()):
            console.print(f"{stamp_err('SECURITY')} Path traversal rejected for plugin_id.")
            return 2
        if not resolved_target.exists():
            resolved_target.write_text(f"# Plugin configuration for {plugin_id}\nenabled: true\n", encoding="utf-8")
        edit_target = str(resolved_target)
        is_plugin = True
    else:
        edit_target = getattr(args, "config", None) or resolve_config_path()
        is_plugin = False

    editor = os.environ.get("EDITOR") or ("notepad" if sys.platform == "win32" else "nano")
    if any(ch in editor for ch in (";", "&", "|", "`", "$", "<", ">", "\n", "\r")):
        console.print(f"{stamp_err('SECURITY')} Rejected unsafe $EDITOR value containing shell metacharacters.")
        return 2
    editor_cmd = shlex.split(editor, posix=(sys.platform != "win32"))
    if not editor_cmd:
        console.print(f"{stamp_err('SECURITY')} Empty $EDITOR command.")
        return 2

    def _resolve_editor_exe_sync(cmd_name: str) -> Optional[str]:
        resolved = shutil.which(cmd_name)
        if resolved is not None:
            return resolved
        cand_path = Path(cmd_name)
        return str(cand_path.resolve()) if cand_path.is_file() else None

    exe_path = await asyncio.to_thread(_resolve_editor_exe_sync, editor_cmd[0])
    if exe_path is None:
        console.print(f"{stamp_err('SECURITY')} $EDITOR executable '{escape(editor_cmd[0])}' not found on PATH.")
        return 2
    exe_stem = Path(exe_path).stem.lower()
    if exe_stem not in _ALLOWED_EDITORS:
        console.print(f"{stamp_err('SECURITY')} Rejected non-allowlisted $EDITOR executable '{escape(exe_stem)}'.")
        return 2
    editor_cmd[0] = exe_path

    console.print(f"{stamp_info('EDIT')} Opening {escape(edit_target)} with {escape(editor_cmd[0])}...")

    def _backup_if_exists(target: str) -> Optional[str]:
        if not os.path.exists(target):
            return None
        try:
            return str(AtomicConfigWriter.backup(target))
        except Exception:
            return None

    def _load_yaml_sync(target: str) -> Any:
        with open(target, "r", encoding="utf-8") as f:
            return yaml.safe_load(f)

    def _restore_if_exists(b_path: Optional[str], target: str) -> bool:
        if b_path and os.path.exists(b_path):
            shutil.copy2(b_path, target)
            return True
        return False

    backup_path = await asyncio.to_thread(_backup_if_exists, edit_target)
    try:
        res = await asyncio.to_thread(subprocess.run, [*editor_cmd, edit_target])
        if res.returncode != 0:
            console.print(f"{stamp_err('EDIT')} Editor exited with status {res.returncode}.")
            return res.returncode
        if is_plugin:
            try:
                await asyncio.to_thread(_load_yaml_sync, edit_target)
                console.print(f"{stamp_ok('VALIDATED')} Plugin configuration '{escape(str(plugin_id))}' is valid YAML.")
                return 0
            except Exception as y_err:
                console.print(f"{stamp_err('INVALID')} YAML syntax error in plugin config: {escape(str(y_err))}")
                return 1
        try:
            cfg = await asyncio.to_thread(cli_main.load_settings, edit_target)
            validate_config(cfg)
            console.print(f"{stamp_ok('VALIDATED')} Configuration file is valid and ready.")
            return 0
        except Exception as val_err:
            console.print(f"{stamp_err('INVALID')} Configuration error detected: {escape(str(val_err))}")
            if await asyncio.to_thread(_restore_if_exists, backup_path, edit_target):
                console.print(f"{stamp_warn('RESTORED')} Restored previous valid configuration from backup.")
            return 1
    except Exception as e:
        console.print(f"{stamp_err('EDIT')} Failed to launch editor: {escape(str(e))}")
        return 1
