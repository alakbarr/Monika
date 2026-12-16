"""Declarative project-local lifecycle hooks loader (.monika/hooks.yaml)."""

from __future__ import annotations

import asyncio
import contextlib
import fnmatch
import json
import logging
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field, field_validator
import yaml

from monika.application.bootstrap import resolve_port
from monika.application.plugins.engine.hooks import HookDispatcher, get_plugin_manager
from monika.application.plugins.manifest import SUPPORTED_HOOKS
from monika.core.security.env_sanitizer import get_sanitized_environment
from monika.core.security.permission_policy import extract_candidate_target_paths
from monika.core.security.terminal_guard import is_hardline_blocked_command
from monika.domain.ports.tool_runtime_port import ToolRuntimePort

logger = logging.getLogger("Monika.Application.Plugins.ProjectHooks")

_PROJECT_HOOKS_OWNER = "project_hooks"


class ProjectHookCommandRule(BaseModel):
    """Single validated command rule bound to a lifecycle hook in .monika/hooks.yaml."""

    id: str | None = None
    command: str
    timeout_seconds: float = Field(default=5.0, ge=0.2, le=30.0)
    fail_closed: bool = False
    enabled: bool = True
    match_tools: list[str] = Field(default_factory=list)
    match_paths: list[str] = Field(default_factory=list)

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


def _rule_matches_invocation(rule: ProjectHookCommandRule, kwargs: dict[str, Any]) -> bool:
    if rule.match_tools:
        tool_name = str(kwargs.get("tool_name") or kwargs.get("tool") or "").strip().lower()
        if not tool_name or not any(fnmatch.fnmatchcase(tool_name, p.strip().lower()) for p in rule.match_tools):
            return False
    if rule.match_paths:
        cand_paths: list[str] = []
        raw_paths = kwargs.get("paths")
        if isinstance(raw_paths, (list, tuple, set)):
            cand_paths.extend(str(x) for x in raw_paths if x)
        for key in ("path", "file_path", "target_path"):
            if kwargs.get(key):
                cand_paths.append(str(kwargs[key]))
        raw_args = kwargs.get("tool_args") or kwargs.get("args") or kwargs.get("arguments")
        cand_paths.extend(extract_candidate_target_paths(raw_args))
        norm_paths = [p.replace("\\", "/").strip().lower() for p in cand_paths if str(p).strip()]
        if not norm_paths or not any(
            fnmatch.fnmatchcase(p, pat.strip().replace("\\", "/").lower())
            for p in norm_paths
            for pat in rule.match_paths
        ):
            return False
    return True


def _parse_structured_hook_stdout(out_text: str, rule_label: str) -> dict[str, Any]:
    res: dict[str, Any] = {"status": "ok", "stdout": out_text}
    stripped = out_text.strip()
    if not stripped.startswith(("{", "[")):
        return res
    try:
        parsed = json.loads(stripped)
    except ValueError:
        return res
    if not isinstance(parsed, dict):
        return res
    decision = str(parsed.get("decision") or parsed.get("permissionDecision") or "").strip().lower()
    if parsed.get("abort") is True or decision in ("deny", "block"):
        res["abort"] = True
        res["decision"] = "deny"
        res["reason"] = str(parsed.get("reason") or f"Blocked by project hook '{rule_label}'")
        return res
    if decision == "ask":
        res["permission_decision"] = "ask"
        if parsed.get("reason"):
            res["reason"] = str(parsed["reason"])
    if isinstance(parsed.get("updatedInput"), dict):
        res["updated_input"] = parsed["updatedInput"]
    if parsed.get("additionalContext"):
        res["additional_context"] = str(parsed["additionalContext"])
    return res


def _resolve_tool_runtime_port_safe() -> ToolRuntimePort | None:
    try:
        return resolve_port("tool_runtime_port", ToolRuntimePort)
    except RuntimeError, KeyError, LookupError:
        return None


def _make_command_handler(hook_name: str, rule: ProjectHookCommandRule, workspace_root: Path):
    rule_label = rule.id or f"{hook_name}:{_build_command_preview(rule.command)}"

    async def _project_hook_handler(**kwargs: Any) -> dict[str, Any] | None:
        if not _rule_matches_invocation(rule, kwargs):
            return None
        payload_bytes = json.dumps({"event": hook_name, **kwargs}, default=str).encode("utf-8")
        proc = await asyncio.create_subprocess_shell(
            rule.command,
            cwd=str(workspace_root),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=get_sanitized_environment(),
        )
        runtime_port = _resolve_tool_runtime_port_safe()
        job_handle: object | None = None
        if runtime_port is not None and getattr(proc, "pid", None):
            with contextlib.suppress(Exception):
                job_handle = runtime_port.confine_existing_pid_to_win32_job(int(proc.pid))
        try:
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
                    stderr_b.decode("utf-8", errors="replace").strip()
                    or stdout_b.decode("utf-8", errors="replace").strip()
                )
                detail = err_msg or f"exit code {rc}"
                if rule.fail_closed:
                    return {"abort": True, "reason": f"Project hook '{rule_label}' rejected: {detail}"}
                logger.warning("Project hook '%s' exited with %d: %s", rule_label, rc, detail)
                return {"status": "failed", "returncode": rc, "detail": detail}
            out_text = stdout_b.decode("utf-8", errors="replace").strip()
            return _parse_structured_hook_stdout(out_text, rule_label)
        finally:
            if job_handle is not None and runtime_port is not None:
                with contextlib.suppress(Exception):
                    runtime_port.terminate_win32_job(job_handle)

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
