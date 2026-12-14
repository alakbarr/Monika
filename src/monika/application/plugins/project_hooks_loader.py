"""Declarative project-local lifecycle hooks loader (.monika/hooks.yaml)."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field, field_validator
import yaml

from monika.application.plugins.engine.hooks import HookDispatcher, get_plugin_manager
from monika.application.plugins.manifest import SUPPORTED_HOOKS
from monika.core.security.env_sanitizer import get_sanitized_environment
from monika.core.security.terminal_guard import is_hardline_blocked_command

logger = logging.getLogger("Monika.Application.Plugins.ProjectHooks")

_PROJECT_HOOKS_OWNER = "project_hooks"


class ProjectHookCommandRule(BaseModel):
    """Single validated command rule bound to a lifecycle hook in .monika/hooks.yaml."""

    id: str | None = None
    command: str
    timeout_seconds: float = Field(default=5.0, ge=0.2, le=30.0)
    fail_closed: bool = False
    enabled: bool = True

    @field_validator("command")
    @classmethod
    def _validate_command(cls, val: str) -> str:
        cmd = str(val or "").strip()
        if not cmd:
            raise ValueError("Project hook command cannot be empty.")
        blocked, reason = is_hardline_blocked_command(cmd)
        if blocked:
            raise ValueError(f"Hardline security policy rejected hook command: {reason}")
        return cmd


class ProjectHooksManifest(BaseModel):
    """Schema for optional workspace .monika/hooks.yaml file."""

    version: int = 1
    hooks: dict[str, list[ProjectHookCommandRule]] = Field(default_factory=dict)

    @field_validator("hooks")
    @classmethod
    def _validate_hook_names(
        cls, val: dict[str, list[ProjectHookCommandRule]]
    ) -> dict[str, list[ProjectHookCommandRule]]:
        for hook_name in val:
            if hook_name not in SUPPORTED_HOOKS:
                raise ValueError(f"Unsupported hook '{hook_name}'. Supported: {', '.join(SUPPORTED_HOOKS)}")
        return val


def _build_command_preview(command: str, max_len: int = 40) -> str:
    return " ".join(command.split())[:max_len]


def _make_command_handler(hook_name: str, rule: ProjectHookCommandRule, workspace_root: Path):
    rule_label = rule.id or f"{hook_name}:{_build_command_preview(rule.command)}"

    async def _project_hook_handler(**kwargs: Any) -> dict[str, Any] | None:
        payload_bytes = json.dumps({"event": hook_name, **kwargs}, default=str).encode("utf-8")
        proc = await asyncio.create_subprocess_shell(
            rule.command,
            cwd=str(workspace_root),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=get_sanitized_environment(),
        )
        try:
            stdout_b, stderr_b = await asyncio.wait_for(
                proc.communicate(input=payload_bytes),
                timeout=rule.timeout_seconds,
            )
        except TimeoutError:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
                await proc.wait()
            if rule.fail_closed:
                return {"abort": True, "reason": f"Project hook '{rule_label}' timed out."}
            logger.warning("Project hook '%s' timed out after %.1fs.", rule_label, rule.timeout_seconds)
            return None

        rc = int(proc.returncode or 0)
        if rc != 0:
            err_msg = (
                stderr_b.decode("utf-8", errors="replace").strip() or stdout_b.decode("utf-8", errors="replace").strip()
            )
            detail = err_msg or f"exit code {rc}"
            if rule.fail_closed:
                return {"abort": True, "reason": f"Project hook '{rule_label}' rejected: {detail}"}
            logger.warning("Project hook '%s' exited with %d: %s", rule_label, rc, detail)
            return {"status": "failed", "returncode": rc, "detail": detail}
        return {"status": "ok", "stdout": stdout_b.decode("utf-8", errors="replace").strip()}

    _project_hook_handler.__name__ = f"project_hook[{rule_label}]"
    return _project_hook_handler


def load_project_hooks(
    workspace_root: Path | str | None = None,
    *,
    dispatcher: HookDispatcher | None = None,
) -> list[str]:
    """Validate and register workspace .monika/hooks.yaml rules into HookDispatcher."""
    root = (Path(workspace_root) if workspace_root is not None else Path.cwd()).resolve()
    disp = dispatcher if dispatcher is not None else get_plugin_manager()
    disp.unregister_owner(_PROJECT_HOOKS_OWNER)

    hooks_file = root / ".monika" / "hooks.yaml"
    if not hooks_file.is_file():
        return []

    raw = yaml.safe_load(hooks_file.read_text(encoding="utf-8")) or {}
    if not isinstance(raw, dict):
        raise ValueError(f"Invalid .monika/hooks.yaml structure in {hooks_file}")
    manifest = ProjectHooksManifest(**raw)

    registered: list[str] = []
    for hook_name, rules in manifest.hooks.items():
        for rule in rules:
            if not rule.enabled:
                continue
            handler = _make_command_handler(hook_name, rule, root)
            disp.register_hook(hook_name, handler, owner=_PROJECT_HOOKS_OWNER)
            registered.append(hook_name)
    return registered


async def emit_lifecycle_hook_safe(hook_name: str, **kwargs: Any) -> list[Any]:
    """Non-fatally emit a lifecycle hook on HookDispatcher without breaking callers."""
    try:
        return await get_plugin_manager().emit(hook_name, **kwargs)
    except Exception as exc:
        logger.debug("Lifecycle hook '%s' emission skipped cleanly: %s", hook_name, exc)
        return []


__all__ = [
    "ProjectHookCommandRule",
    "ProjectHooksManifest",
    "emit_lifecycle_hook_safe",
    "load_project_hooks",
]
