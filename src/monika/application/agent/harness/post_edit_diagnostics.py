"""Bounded 3-tier diff-filtered post-edit diagnostics and POST_EDIT hook emitter."""

from __future__ import annotations

import ast
import asyncio
import contextlib
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, replace
import json
import logging
import os
from pathlib import Path
import shutil
import sys
import time
from typing import Any

import yaml

from monika.application.agent.harness.tool_scheduler import PlannedToolCall, ToolCallOutcome
from monika.application.bootstrap import resolve_port
from monika.application.plugins.engine.hooks import PluginHook, get_plugin_manager
from monika.core.security.env_sanitizer import get_sanitized_environment
from monika.domain.ports.tool_runtime_port import ToolRuntimePort

logger = logging.getLogger("Monika.Application.Agent.PostEditDiagnostics")


def _resolve_lsp_service() -> Any:
    try:
        return resolve_port("tool_runtime_port", ToolRuntimePort).get_lsp_service()
    except Exception:
        return None


EDIT_TOOLS: frozenset[str] = frozenset(
    {
        "write_file",
        "edit_file",
        "patch",
        "apply_file_patch",
        "patch_source_file",
    }
)
DEFAULT_DIAGNOSTICS_TIMEOUT_S = 2.5
MAX_DIAGNOSTICS_REPORTED = 10
_MAX_DIAGNOSTIC_FILE_BYTES = 2 * 1024 * 1024
_TIER3_SKIP_EXTENSIONS: frozenset[str] = frozenset(
    {
        "",
        ".md",
        ".markdown",
        ".txt",
        ".csv",
        ".tsv",
        ".log",
        ".rst",
        ".png",
        ".jpg",
        ".jpeg",
        ".gif",
        ".svg",
        ".webp",
        ".lock",
    }
)
_PY_EXTENSIONS = frozenset({".py", ".pyi"})
_JS_TS_EXTENSIONS = frozenset({".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs"})
_YAML_EXTENSIONS = frozenset({".yaml", ".yml"})


@dataclass(frozen=True, slots=True)
class DiagnosticIssue:
    """Single structured post-edit syntax, lint, or type finding."""

    path: str
    line: int
    code: str
    message: str
    source: str

    def baseline_key(self) -> tuple[int, str, str]:
        return (self.line, self.code, self.message)

    def format_line(self) -> str:
        return f"- {self.path}:{self.line} [{self.code}] {self.message} ({self.source})"


@dataclass(frozen=True)
class PostEditDiagnosticsReport:
    """Aggregated diff-filtered diagnostics attached to an edit outcome."""

    issues: tuple[DiagnosticIssue, ...]
    total_new_count: int
    truncated: bool
    rendered: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "issues": [asdict(i) for i in self.issues],
            "total_new_count": self.total_new_count,
            "truncated": self.truncated,
        }


def extract_edited_paths(
    tool_name: str,
    tool_args: Mapping[str, Any] | None,
    outcome_content: str = "",
    *,
    workspace_root: Path | None = None,
) -> list[Path]:
    """Extract unique resolved target paths touched by an editing tool call."""
    if tool_name not in EDIT_TOOLS:
        return []
    root = (workspace_root or Path.cwd()).resolve()
    raw_candidates: list[str] = []

    if isinstance(tool_args, Mapping):
        for key in ("file_path", "path", "target_path"):
            val = tool_args.get(key)
            if isinstance(val, str) and val.strip():
                raw_candidates.append(val.strip())
        if tool_name == "apply_file_patch" and tool_args.get("patch_text"):
            try:
                from monika.application.analysis.tools.file_patch_engine import V4APatchParser

                for op in V4APatchParser.parse(str(tool_args["patch_text"])):
                    for attr in ("path", "new_path"):
                        op_val = getattr(op, attr, None)
                        if op_val:
                            raw_candidates.append(str(op_val))
            except Exception as exc:
                logger.debug("Patch path extraction skipped: %s", exc)

    stripped = outcome_content.strip()
    if stripped.startswith("{"):
        try:
            payload = json.loads(stripped)
            for key in ("file_path", "path"):
                val = payload.get(key)
                if isinstance(val, str) and val.strip():
                    raw_candidates.append(val.strip())
            files_mod = payload.get("files_modified")
            if isinstance(files_mod, list):
                raw_candidates.extend(str(item).strip() for item in files_mod if str(item).strip())
        except json.JSONDecodeError:
            logger.debug("Ignored non-JSON tool outcome while extracting edited paths")

    resolved: list[Path] = []
    seen: set[Path] = set()
    for raw in raw_candidates:
        cand = Path(raw)
        if not cand.is_absolute():
            cand = root / cand
        norm = cand.resolve()
        if norm not in seen:
            seen.add(norm)
            resolved.append(norm)
    return resolved


def _resolve_ruff_binary(explicit: str | None, *, is_windows: bool | None = None) -> str | None:
    if explicit is not None:
        return explicit or None
    win = (os.name == "nt") if is_windows is None else is_windows
    exe_dir = Path(sys.executable).resolve().parent
    local = exe_dir / ("ruff.exe" if win else "ruff")
    if local.is_file():
        return str(local)
    return shutil.which("ruff")


def _resolve_oxlint_binary(
    explicit: str | None, workspace_root: Path | None = None, *, is_windows: bool | None = None
) -> str | None:
    if explicit is not None:
        return explicit or None
    win = (os.name == "nt") if is_windows is None else is_windows
    root = (workspace_root or Path.cwd()).resolve()
    bin_dir = root / "frontend" / "node_modules" / ".bin"
    candidates = ("oxlint.cmd", "oxlint") if win else ("oxlint",)
    for name in candidates:
        cand = bin_dir / name
        if cand.is_file():
            return str(cand)
    return shutil.which("oxlint")


async def _run_cli_with_timeout(
    cmd: list[str], *, cwd: Path, timeout_s: float, is_windows: bool | None = None
) -> tuple[int, str]:
    win = (os.name == "nt") if is_windows is None else is_windows
    actual_cmd = list(cmd)
    if win and actual_cmd and actual_cmd[0].lower().endswith((".cmd", ".bat")):
        comspec = os.environ.get("COMSPEC", "cmd.exe")
        actual_cmd = [comspec, "/c", *actual_cmd]
    proc = await asyncio.create_subprocess_exec(
        *actual_cmd,
        cwd=str(cwd),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=get_sanitized_environment(),
    )
    try:
        stdout_b, _stderr_b = await asyncio.wait_for(proc.communicate(), timeout=max(0.05, timeout_s))
        return int(proc.returncode or 0), stdout_b.decode("utf-8", errors="replace")
    except TimeoutError:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
            await proc.wait()
        raise


def _parse_python_ast_issue(path: Path, text: str) -> list[DiagnosticIssue]:
    try:
        ast.parse(text, filename=str(path))
        return []
    except SyntaxError as exc:
        return [
            DiagnosticIssue(
                path=str(path),
                line=int(exc.lineno or 1),
                code="SYNTAX",
                message=str(exc.msg),
                source="ast",
            )
        ]


def _parse_json_or_yaml_issue(path: Path, text: str, ext: str) -> list[DiagnosticIssue]:
    if ext == ".json":
        try:
            json.loads(text)
            return []
        except json.JSONDecodeError as exc:
            return [DiagnosticIssue(path=str(path), line=int(exc.lineno), code="JSON", message=exc.msg, source="json")]
    try:
        yaml.safe_load(text)
        return []
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        line = int(getattr(mark, "line", 0)) + 1 if mark is not None else 1
        return [
            DiagnosticIssue(path=str(path), line=line, code="YAML", message=str(exc).splitlines()[0], source="yaml")
        ]


def _parse_ruff_json(path: Path, raw_stdout: str) -> list[DiagnosticIssue]:
    if not raw_stdout.strip():
        return []
    try:
        data = json.loads(raw_stdout)
    except json.JSONDecodeError:
        return []
    if not isinstance(data, list):
        return []
    issues: list[DiagnosticIssue] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        raw_loc = item.get("location")
        loc: dict[str, Any] = raw_loc if isinstance(raw_loc, dict) else {}
        issues.append(
            DiagnosticIssue(
                path=str(path),
                line=int(loc.get("row", 1) or 1),
                code=str(item.get("code") or "RUFF"),
                message=str(item.get("message") or ""),
                source="ruff",
            )
        )
    return issues


def _parse_oxlint_json(path: Path, raw_stdout: str, text: str) -> list[DiagnosticIssue]:
    if not raw_stdout.strip():
        return []
    try:
        data = json.loads(raw_stdout)
    except json.JSONDecodeError:
        return []
    raw_diags = data.get("diagnostics", []) if isinstance(data, dict) else (data if isinstance(data, list) else [])
    issues: list[DiagnosticIssue] = []
    for item in raw_diags:
        if not isinstance(item, dict):
            continue
        line = 1
        labels = item.get("labels")
        if isinstance(labels, list) and labels and isinstance(labels[0], dict):
            span = labels[0].get("span")
            if isinstance(span, dict) and isinstance(span.get("offset"), int):
                offset = max(0, min(int(span["offset"]), len(text)))
                line = text[:offset].count("\n") + 1
        issues.append(
            DiagnosticIssue(
                path=str(path),
                line=line,
                code=str(item.get("code") or "OXLINT"),
                message=str(item.get("message") or ""),
                source="oxlint",
            )
        )
    return issues


async def _collect_single_file_diagnostics(
    path: Path,
    *,
    timeout_s: float,
    lsp_service: Any | None,
    ruff_bin: str | None,
    oxlint_bin: str | None,
    workspace_root: Path | None,
) -> list[DiagnosticIssue]:
    ext = path.suffix.lower()
    if ext in _TIER3_SKIP_EXTENSIONS or not await asyncio.to_thread(path.is_file):
        return []
    size = await asyncio.to_thread(lambda: path.stat().st_size)
    if size > _MAX_DIAGNOSTIC_FILE_BYTES:
        return []

    eff_lsp = lsp_service if lsp_service is not None else _resolve_lsp_service()
    if eff_lsp is not None and eff_lsp.has_active_server(ext):
        try:
            lsp_res = await asyncio.wait_for(eff_lsp.query("diagnostics", path, 1, 1), timeout=min(timeout_s, 1.5))
            if getattr(lsp_res, "status", None) == "ok":
                return [
                    DiagnosticIssue(
                        path=str(loc.get("path") or path),
                        line=int(loc.get("start_line", 1) or 1),
                        code=str(loc.get("code") or "LSP"),
                        message=str(loc.get("message") or ""),
                        source=f"lsp:{getattr(lsp_res, 'server', 'active')}",
                    )
                    for loc in getattr(lsp_res, "locations", [])
                ]
        except Exception as exc:
            logger.debug("Tier 1 LSP diagnostics fell back cleanly for %s: %s", path, exc)

    text = await asyncio.to_thread(path.read_text, encoding="utf-8", errors="replace")
    if ext in _PY_EXTENSIONS:
        issues = await asyncio.to_thread(_parse_python_ast_issue, path, text)
        ruff_exe = _resolve_ruff_binary(ruff_bin)
        if ruff_exe and not issues:
            try:
                _rc, out = await _run_cli_with_timeout(
                    [ruff_exe, "check", "--isolated", "--select=E,F", "--output-format=json", str(path)],
                    cwd=path.parent,
                    timeout_s=timeout_s,
                )
                issues.extend(_parse_ruff_json(path, out))
            except (TimeoutError, OSError) as exc:
                logger.debug("Ruff post-edit check skipped for %s: %s", path, exc)
        return issues

    if ext in _JS_TS_EXTENSIONS:
        oxlint_exe = _resolve_oxlint_binary(oxlint_bin, workspace_root=workspace_root)
        if not oxlint_exe:
            return []
        try:
            _rc, out = await _run_cli_with_timeout(
                [oxlint_exe, "--format", "json", str(path)],
                cwd=path.parent,
                timeout_s=timeout_s,
            )
            return _parse_oxlint_json(path, out, text)
        except (TimeoutError, OSError) as exc:
            logger.debug("Oxlint post-edit check skipped for %s: %s", path, exc)
            return []

    if ext == ".json" or ext in _YAML_EXTENSIONS:
        return await asyncio.to_thread(_parse_json_or_yaml_issue, path, text, ext)

    return []


async def capture_diagnostics_baseline(
    paths: Sequence[Path],
    *,
    timeout_s: float = 1.5,
    lsp_service: Any | None = None,
    ruff_bin: str | None = None,
    oxlint_bin: str | None = None,
    workspace_root: Path | None = None,
) -> dict[str, set[tuple[int, str, str]]]:
    """Snapshot pre-existing issues for existing files so post-edit reporting is diff-filtered."""
    baselines: dict[str, set[tuple[int, str, str]]] = {}
    deadline = time.monotonic() + max(0.2, min(timeout_s, DEFAULT_DIAGNOSTICS_TIMEOUT_S))
    for path in paths:
        if not path.is_file():
            continue
        rem = deadline - time.monotonic()
        if rem <= 0.05:
            break
        issues = await _collect_single_file_diagnostics(
            path,
            timeout_s=rem,
            lsp_service=lsp_service,
            ruff_bin=ruff_bin,
            oxlint_bin=oxlint_bin,
            workspace_root=workspace_root,
        )
        baselines[str(path.resolve())] = {issue.baseline_key() for issue in issues}
    return baselines


async def collect_post_edit_diagnostics(
    paths: Sequence[Path],
    *,
    baselines: Mapping[str, set[tuple[int, str, str]]] | None = None,
    timeout_s: float = DEFAULT_DIAGNOSTICS_TIMEOUT_S,
    lsp_service: Any | None = None,
    ruff_bin: str | None = None,
    oxlint_bin: str | None = None,
    workspace_root: Path | None = None,
) -> PostEditDiagnosticsReport:
    """Collect diff-filtered post-edit diagnostics bounded by timeout_s and max 10 findings."""
    capped_timeout = max(0.1, min(timeout_s, DEFAULT_DIAGNOSTICS_TIMEOUT_S))
    deadline = time.monotonic() + capped_timeout
    new_issues: list[DiagnosticIssue] = []

    for path in paths:
        rem = deadline - time.monotonic()
        if rem <= 0.05:
            break
        issues = await _collect_single_file_diagnostics(
            path,
            timeout_s=rem,
            lsp_service=lsp_service,
            ruff_bin=ruff_bin,
            oxlint_bin=oxlint_bin,
            workspace_root=workspace_root,
        )
        existing_keys = baselines.get(str(path.resolve()), set()) if baselines else set()
        for issue in issues:
            if issue.code == "SYNTAX" or issue.baseline_key() not in existing_keys:
                new_issues.append(issue)

    total_new = len(new_issues)
    truncated = total_new > MAX_DIAGNOSTICS_REPORTED
    kept = tuple(new_issues[:MAX_DIAGNOSTICS_REPORTED])
    if not kept:
        return PostEditDiagnosticsReport(issues=(), total_new_count=0, truncated=False, rendered="")

    lines = [f"[POST-EDIT DIAGNOSTICS | {total_new} new issue(s)]", *(i.format_line() for i in kept)]
    if truncated:
        lines.append(f"... (+{total_new - MAX_DIAGNOSTICS_REPORTED} more diagnostics omitted)")
    return PostEditDiagnosticsReport(
        issues=kept,
        total_new_count=total_new,
        truncated=truncated,
        rendered="\n".join(lines),
    )


async def capture_batch_edit_baselines(
    calls: Sequence[PlannedToolCall],
    *,
    workspace_root: Path | None = None,
) -> dict[str, set[tuple[int, str, str]]]:
    """Capture pre-edit baselines for all target paths referenced in a tool batch."""
    paths: list[Path] = []
    seen: set[Path] = set()
    for call in calls:
        for p in extract_edited_paths(call.name, call.arguments, workspace_root=workspace_root):
            if p not in seen:
                seen.add(p)
                paths.append(p)
    if not paths:
        return {}
    return await capture_diagnostics_baseline(paths, workspace_root=workspace_root)


async def enrich_outcomes_after_execution(
    outcomes: list[ToolCallOutcome],
    call_args_by_id: Mapping[str, Any],
    *,
    baselines: Mapping[str, set[tuple[int, str, str]]] | None = None,
    stage_name: str = "general",
    workspace_root: Path | None = None,
    timeout_s: float = DEFAULT_DIAGNOSTICS_TIMEOUT_S,
) -> list[ToolCallOutcome]:
    """Emit POST_TOOL_CALL/ON_TOOL_EXECUTION and run bounded POST_EDIT diagnostics."""
    plugin_mgr = get_plugin_manager()
    enriched: list[ToolCallOutcome] = []
    for outcome in outcomes:
        call_args = call_args_by_id.get(outcome.call_id)
        for hook_name in (PluginHook.POST_TOOL_CALL, PluginHook.ON_TOOL_EXECUTION):
            try:
                await plugin_mgr.emit(
                    hook_name,
                    tool_name=outcome.name,
                    args=call_args,
                    result=outcome.content,
                    is_error=outcome.is_error,
                    stage_name=stage_name,
                )
            except Exception as exc:
                logger.debug("%s plugin hook emission notice: %s", hook_name, exc)

        if outcome.is_error or outcome.name not in EDIT_TOOLS:
            enriched.append(outcome)
            continue
        paths = extract_edited_paths(
            outcome.name,
            call_args,
            outcome.content,
            workspace_root=workspace_root,
        )
        if not paths:
            enriched.append(outcome)
            continue
        report = await collect_post_edit_diagnostics(
            paths,
            baselines=baselines,
            timeout_s=timeout_s,
            workspace_root=workspace_root,
        )
        try:
            await plugin_mgr.emit(
                PluginHook.POST_EDIT,
                tool_name=outcome.name,
                paths=[str(p) for p in paths],
                diagnostics=report.to_dict(),
                stage_name=stage_name,
            )
        except Exception as exc:
            logger.debug("POST_EDIT plugin hook emission notice: %s", exc)
        if report.rendered:
            enriched.append(replace(outcome, content=f"{outcome.content}\n\n{report.rendered}"))
        else:
            enriched.append(outcome)
    return enriched


async def execute_batch_with_post_edit(
    scheduler: Any,
    *,
    calls: Sequence[PlannedToolCall],
    execute_fn: Callable[[PlannedToolCall], Awaitable[ToolCallOutcome]],
    stage_name: str = "general",
    guard_context: Mapping[str, Any] | None = None,
    workspace_root: Path | None = None,
    timeout_s: float = DEFAULT_DIAGNOSTICS_TIMEOUT_S,
    steering_check_fn: Callable[[], bool] | None = None,
) -> list[ToolCallOutcome]:
    """Capture edit baselines, execute a planned batch, and attach diff-filtered diagnostics."""
    eff_root = workspace_root
    if eff_root is None and isinstance(guard_context, Mapping) and guard_context.get("workspace_cwd"):
        eff_root = Path(str(guard_context["workspace_cwd"]))
    baselines = await capture_batch_edit_baselines(calls, workspace_root=eff_root)
    batch_kwargs: dict[str, Any] = {"calls": calls, "execute_fn": execute_fn}
    if steering_check_fn is not None:
        try:
            import inspect

            if "steering_check_fn" in inspect.signature(scheduler.execute_batch).parameters:
                batch_kwargs["steering_check_fn"] = steering_check_fn
        except (TypeError, ValueError) as sig_exc:
            logger.debug("Skipped steering_check_fn inspection on execute_batch: %s", sig_exc)
    outcomes = await scheduler.execute_batch(**batch_kwargs)
    call_args_by_id = {c.call_id: c.arguments for c in calls}
    return await enrich_outcomes_after_execution(
        outcomes,
        call_args_by_id,
        baselines=baselines,
        stage_name=stage_name,
        workspace_root=eff_root,
        timeout_s=timeout_s,
    )


async def run_single_post_edit_for_result(
    tool_name: str,
    tool_args: Mapping[str, Any] | None,
    res_obj: Any,
    *,
    baselines: Mapping[str, set[tuple[int, str, str]]] | None = None,
    stage_name: str = "general",
    workspace_root: Path | None = None,
    timeout_s: float = DEFAULT_DIAGNOSTICS_TIMEOUT_S,
) -> Any:
    """Attach diff-filtered diagnostics and emit POST_EDIT for legacy dict/str tool results."""
    if tool_name not in EDIT_TOOLS:
        return res_obj
    if isinstance(res_obj, dict) and (res_obj.get("status") == "error" or res_obj.get("error")):
        return res_obj
    raw_text = json.dumps(res_obj, default=str) if isinstance(res_obj, dict) else str(res_obj or "")
    paths = extract_edited_paths(tool_name, tool_args, raw_text, workspace_root=workspace_root)
    if not paths:
        return res_obj
    report = await collect_post_edit_diagnostics(
        paths,
        baselines=baselines,
        timeout_s=timeout_s,
        workspace_root=workspace_root,
    )
    try:
        await get_plugin_manager().emit(
            PluginHook.POST_EDIT,
            tool_name=tool_name,
            paths=[str(p) for p in paths],
            diagnostics=report.to_dict(),
            stage_name=stage_name,
        )
    except Exception as exc:
        logger.debug("POST_EDIT plugin hook emission notice: %s", exc)
    if not report.rendered:
        return res_obj
    if isinstance(res_obj, dict):
        updated = dict(res_obj)
        updated["post_edit_diagnostics"] = report.rendered
        return updated
    return f"{raw_text}\n\n{report.rendered}"


__all__ = [
    "DEFAULT_DIAGNOSTICS_TIMEOUT_S",
    "DiagnosticIssue",
    "EDIT_TOOLS",
    "MAX_DIAGNOSTICS_REPORTED",
    "PostEditDiagnosticsReport",
    "capture_batch_edit_baselines",
    "capture_diagnostics_baseline",
    "collect_post_edit_diagnostics",
    "enrich_outcomes_after_execution",
    "execute_batch_with_post_edit",
    "extract_edited_paths",
    "run_single_post_edit_for_result",
]
