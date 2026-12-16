"""Ordered concurrency pool and tool call recovery for tool execution.

Provides the 3-stage ordered concurrency pool and 3-layer ToolCallRecovery:
- Stage 1: Serial preparation in model emission order.
- Stage 2: Concurrency-bounded execution (parallel-safe) or exclusive serial barriers.
- Stage 3: Contiguous Head-of-Line commit order for deterministic replay.
- Missing result synthesis for aborted/unstarted/unresolved tool calls.
"""

from __future__ import annotations

import asyncio
import base64
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
import inspect
import json
from pathlib import Path
from typing import Any


@dataclass(frozen=True, slots=True)
class PlannedToolCall:
    """A planned tool call emitted by the assistant."""

    call_id: str
    name: str
    arguments: dict[str, Any]
    is_concurrency_safe: bool = False


@dataclass(frozen=True, slots=True)
class ToolOutcome:
    """Unified tool handler output contract (Phase 2.1)."""

    output: str
    is_error: bool = False
    concludes_turn: bool = False
    deferred_contexts: list[str] = field(default_factory=list)
    attachments: list[dict[str, Any]] = field(default_factory=list)
    truncated: bool = False


def normalize_tool_outcome(raw: Any) -> ToolOutcome:
    """Normalize legacy string/dict tool returns into a structured ToolOutcome."""
    if isinstance(raw, ToolOutcome):
        return raw
    if isinstance(raw, dict):
        if "output" in raw:
            return ToolOutcome(
                output=str(raw.get("output", "")),
                is_error=bool(raw.get("is_error", False)),
                concludes_turn=bool(raw.get("concludes_turn", False)),
                deferred_contexts=list(raw.get("deferred_contexts") or []),
                attachments=list(raw.get("attachments") or []),
                truncated=bool(raw.get("truncated", False)),
            )
        is_err = raw.get("status") == "error" or bool(raw.get("error"))
        return ToolOutcome(
            output=json.dumps(raw, default=str),
            is_error=is_err,
            concludes_turn=bool(raw.get("concludes_turn", False)),
            deferred_contexts=list(raw.get("deferred_contexts") or []),
            attachments=list(raw.get("attachments") or []),
            truncated=bool(raw.get("truncated", False)),
        )
    text = "" if raw is None else str(raw)
    return ToolOutcome(output=text, is_error=text.lstrip().startswith("[ERROR]"))


@dataclass(frozen=True, slots=True)
class ToolCallOutcome:
    """Outcome of a tool execution ready for the session surface."""

    call_id: str
    name: str
    content: str
    is_error: bool = False
    error_code: str | None = None
    additional_contexts: list[dict[str, Any]] = field(default_factory=list)
    media_blocks: list[dict[str, Any]] = field(default_factory=list)
    presentation_card: dict[str, Any] | None = None


_VISUAL_FILE_TOOL_NAMES = frozenset(
    {
        "capture_terminal_screenshot",
        "capture_mt5_chart_screenshot",
        "chart_vision_analyze",
        "computer_use",
        "get_chart",
        "inspect_user_chart",
        "plot_price_chart",
    }
)
_HD_CHART_TOOL_NAMES = frozenset({"inspect_user_chart"})
_IMAGE_MIME_BY_SUFFIX = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
}


def _normalize_image_block(block: dict[str, Any]) -> dict[str, Any] | None:
    b_type = str(block.get("type") or "").strip().lower()
    if b_type == "image":
        src = block.get("source")
        if isinstance(src, dict) and src.get("data"):
            return {
                "type": "image",
                "source": {
                    "type": "base64",
                    "media_type": str(src.get("media_type") or "image/png"),
                    "data": str(src["data"]),
                },
            }
    elif b_type == "image_url":
        img = block.get("image_url")
        url = str(img.get("url") if isinstance(img, dict) else (img or ""))
        if url.startswith("data:image/") and ";base64," in url:
            header, b64 = url.split(";base64,", 1)
            mime = header[5:] or "image/png"
            if b64:
                return {
                    "type": "image",
                    "source": {"type": "base64", "media_type": mime, "data": b64},
                }
    return None


def _strip_nested_media(
    obj: Any,
    media_blocks: list[dict[str, Any]],
) -> Any:
    """Recursively extract image blocks and strip base64 bloat from nested payload structures."""
    if isinstance(obj, str):
        if obj.startswith("data:image/") and ";base64," in obj:
            header, b64 = obj.split(";base64,", 1)
            mime = header[5:] or "image/png"
            if b64:
                media_blocks.append({"type": "image", "source": {"type": "base64", "media_type": mime, "data": b64}})
            return "[image attached natively for multimodal inference]"
        return obj
    if isinstance(obj, list):
        kept: list[Any] = []
        for item in obj:
            if isinstance(item, dict):
                norm = _normalize_image_block(item)
                if norm is not None:
                    media_blocks.append(norm)
                    continue
            kept.append(_strip_nested_media(item, media_blocks))
        return kept
    if isinstance(obj, dict):
        cleaned_obj: dict[str, Any] = {}
        for k, v in obj.items():
            if k in ("image_base64", "base64_image") and isinstance(v, str) and len(v) > 256:
                mime = str(obj.get("media_type") or obj.get("mime_type") or "image/png")
                media_blocks.append({"type": "image", "source": {"type": "base64", "media_type": mime, "data": v}})
                cleaned_obj[k] = "[image attached natively for multimodal inference]"
            else:
                cleaned_obj[k] = _strip_nested_media(v, media_blocks)
        return cleaned_obj
    return obj


def extract_media_blocks_from_tool_result(
    res: Any,
    *,
    tool_name: str = "",
) -> tuple[Any, list[dict[str, Any]]]:
    """Extract native image blocks from a tool result and recursively strip base64 bloat."""
    parsed = res
    was_json_str = False
    if isinstance(res, str):
        stripped = res.strip()
        if stripped.startswith("{"):
            try:
                loaded = json.loads(stripped)
                parsed = loaded
                was_json_str = True
            except ValueError, TypeError:
                return res, []
        else:
            return res, []

    if not isinstance(parsed, dict):
        return res, []

    media_blocks: list[dict[str, Any]] = []
    cleaned = dict(parsed)

    for key in ("content_blocks", "media_blocks"):
        raw_blocks = cleaned.get(key)
        if not isinstance(raw_blocks, list):
            continue
        remaining: list[Any] = []
        for blk in raw_blocks:
            if isinstance(blk, dict):
                norm = _normalize_image_block(blk)
                if norm is not None:
                    media_blocks.append(norm)
                    continue
            remaining.append(blk)
        if len(remaining) != len(raw_blocks):
            cleaned[key] = remaining

    uri = cleaned.get("image_data_uri")
    if isinstance(uri, str) and uri.startswith("data:image/") and ";base64," in uri:
        if not media_blocks:
            header, b64 = uri.split(";base64,", 1)
            mime = header[5:] or "image/png"
            if b64:
                media_blocks.append({"type": "image", "source": {"type": "base64", "media_type": mime, "data": b64}})
        cleaned["image_data_uri"] = "[image attached natively for multimodal inference]"

    for k, v in list(cleaned.items()):
        if isinstance(v, (dict, list)) and k not in ("content_blocks", "media_blocks"):
            cleaned[k] = _strip_nested_media(v, media_blocks)

    if not media_blocks:
        t_low = (tool_name or "").strip().lower()
        fpath = cleaned.get("file_path") or cleaned.get("screenshot_path") or cleaned.get("image_path")
        if (
            isinstance(fpath, str)
            and fpath.strip()
            and (t_low in _VISUAL_FILE_TOOL_NAMES or "screenshot" in t_low or "vision" in t_low)
        ):
            p = Path(fpath)
            mime = _IMAGE_MIME_BY_SUFFIX.get(p.suffix.lower())
            if mime and p.is_file() and p.stat().st_size <= 5_000_000:
                raw_bytes = p.read_bytes()
                if raw_bytes:
                    budget_bytes = 1024 * 1024 if t_low in _HD_CHART_TOOL_NAMES else 256 * 1024
                    if len(raw_bytes) > budget_bytes:
                        try:
                            from monika.application.analysis.tools.domain.multimodal_tools import (
                                VisionImageProcessor,
                            )

                            clamped, clamped_mime = (
                                VisionImageProcessor.clamp_hd_chart_to_budget(raw_bytes)
                                if t_low in _HD_CHART_TOOL_NAMES
                                else VisionImageProcessor.clamp_image_to_budget(raw_bytes)
                            )
                            raw_bytes = clamped
                            if clamped_mime and clamped_mime != "application/octet-stream":
                                mime = clamped_mime
                        except Exception as exc:
                            import logging as _logging

                            _logging.getLogger("monika.suppressed").debug(f"Visual clamp skipped: {exc}")
                    media_blocks.append(
                        {
                            "type": "image",
                            "source": {
                                "type": "base64",
                                "media_type": mime,
                                "data": base64.b64encode(raw_bytes).decode("ascii"),
                            },
                        }
                    )

    if was_json_str:
        return json.dumps(cleaned, default=str), media_blocks
    return cleaned, media_blocks


@dataclass
class _PendingCallState:
    call_id: str
    name: str
    arguments: dict[str, Any]
    dispatched: bool = False
    completed: bool = False


class ToolCallRecovery:
    """Tracks tool call dispatch lifecycle and synthesizes results for dangling calls."""

    def __init__(self) -> None:
        self._pending: dict[str, _PendingCallState] = {}

    def register_assistant_tool_calls(
        self,
        calls: Sequence[PlannedToolCall] | Sequence[dict[str, Any]],
    ) -> None:
        for call in calls:
            call_id: str
            name: str
            arguments: dict[str, Any]

            if isinstance(call, PlannedToolCall):
                call_id = call.call_id
                name = call.name
                arguments = dict(call.arguments)
            elif isinstance(call, dict):
                call_id = str(call.get("id") or call.get("call_id") or "")
                fn_obj = call.get("function")
                if isinstance(fn_obj, dict):
                    name = str(fn_obj.get("name") or "")
                    args_val = fn_obj.get("arguments")
                    if isinstance(args_val, str):
                        try:
                            parsed = json.loads(args_val)
                            arguments = dict(parsed) if isinstance(parsed, dict) else {"raw": args_val}
                        except Exception:
                            arguments = {"raw": args_val}
                    elif isinstance(args_val, dict):
                        arguments = dict(args_val)
                    else:
                        arguments = {}
                else:
                    name = str(call.get("name") or "")
                    raw_args = call.get("arguments")
                    arguments = dict(raw_args) if isinstance(raw_args, dict) else {}
            else:
                continue

            if call_id:
                self._pending[call_id] = _PendingCallState(
                    call_id=call_id,
                    name=name,
                    arguments=arguments,
                    dispatched=False,
                    completed=False,
                )

    def mark_dispatched(self, call_id: str) -> None:
        if call_id in self._pending:
            self._pending[call_id].dispatched = True

    def mark_completed(self, call_id: str) -> None:
        if call_id in self._pending:
            self._pending[call_id].completed = True

    def synthesize_missing_results(self, aborted: bool = False) -> list[ToolCallOutcome]:
        synthesized: list[ToolCallOutcome] = []
        for state in self._pending.values():
            if state.completed:
                continue

            if state.dispatched:
                synthesized.append(
                    ToolCallOutcome(
                        call_id=state.call_id,
                        name=state.name,
                        content=(
                            "The tool call was dispatched, but the step ended before its result was recorded. "
                            "Check whether the effect already occurred; retry only if the operation is read-only or idempotent."
                        ),
                        is_error=True,
                        error_code="TOOL_OUTCOME_UNKNOWN",
                    )
                )
            elif aborted:
                synthesized.append(
                    ToolCallOutcome(
                        call_id=state.call_id,
                        name=state.name,
                        content="The tool call was aborted before dispatch.",
                        is_error=True,
                        error_code="ABORTED_BEFORE_DISPATCH",
                    )
                )
            else:
                synthesized.append(
                    ToolCallOutcome(
                        call_id=state.call_id,
                        name=state.name,
                        content="The step ended before this tool call was dispatched; the tool did not run.",
                        is_error=True,
                        error_code="TOOL_NOT_STARTED",
                    )
                )
            state.completed = True

        return synthesized


class OrderedToolScheduler:
    """Coordinates tool execution with ordered preparation, bounded concurrency, and Head-of-Line commits."""

    def __init__(self, max_parallel_tool_calls: int = 10) -> None:
        self.max_parallel_tool_calls = max_parallel_tool_calls

    async def execute_batch(
        self,
        calls: Sequence[PlannedToolCall],
        prepare_fn: Callable[[PlannedToolCall], Awaitable[None] | None] | None = None,
        execute_fn: Callable[[PlannedToolCall], Awaitable[ToolCallOutcome]] | None = None,
        commit_fn: Callable[[ToolCallOutcome], Awaitable[None] | None] | None = None,
        cancel_event: asyncio.Event | None = None,
        steering_check_fn: Callable[[], bool] | None = None,
    ) -> list[ToolCallOutcome]:
        if execute_fn is None:
            raise ValueError("execute_fn must be provided to execute_batch.")

        if not calls:
            return []

        # Partition into contiguous parallel-safe groups vs serial barrier calls
        groups: list[list[PlannedToolCall]] = []
        current_group: list[PlannedToolCall] = []
        current_is_safe: bool | None = None

        for call in calls:
            if current_is_safe is None:
                current_is_safe = call.is_concurrency_safe
                current_group.append(call)
            elif call.is_concurrency_safe == current_is_safe and current_is_safe is True:
                current_group.append(call)
            else:
                groups.append(current_group)
                current_group = [call]
                current_is_safe = call.is_concurrency_safe

        groups.append(current_group)

        all_outcomes: list[ToolCallOutcome] = []

        steered = False
        for group in groups:
            if cancel_event is not None and cancel_event.is_set():
                for call in group:
                    cancelled_outcome = ToolCallOutcome(
                        call_id=call.call_id,
                        name=call.name,
                        content="Tool execution cancelled before run.",
                        is_error=True,
                        error_code="CANCELLED",
                    )
                    all_outcomes.append(cancelled_outcome)
                continue
            if steered or (steering_check_fn is not None and steering_check_fn()):
                steered = True
                for call in group:
                    all_outcomes.append(
                        ToolCallOutcome(
                            call_id=call.call_id,
                            name=call.name,
                            content="Tool execution preempted by immediate steering directive.",
                            is_error=True,
                            error_code="STEERING_INTERRUPTED",
                        )
                    )
                continue

            # Stage 1: Serial preparation in model emission order
            if prepare_fn is not None:
                for call in group:
                    if cancel_event is not None and cancel_event.is_set():
                        break
                    res = prepare_fn(call)
                    if inspect.isawaitable(res):
                        await res

            is_parallel = group[0].is_concurrency_safe

            if is_parallel and len(group) > 1:
                # Stage 2: Concurrently bounded execution
                sem = asyncio.Semaphore(self.max_parallel_tool_calls)
                slots: list[ToolCallOutcome | None] = [None] * len(group)
                slot_ready_events = [asyncio.Event() for _ in group]

                async def worker(idx: int, call: PlannedToolCall) -> None:
                    try:
                        async with sem:
                            if cancel_event is not None and cancel_event.is_set():
                                slots[idx] = ToolCallOutcome(
                                    call_id=call.call_id,
                                    name=call.name,
                                    content="Tool execution cancelled.",
                                    is_error=True,
                                    error_code="CANCELLED",
                                )
                                return
                            try:
                                outcome = await execute_fn(call)
                            except asyncio.CancelledError:
                                slots[idx] = ToolCallOutcome(
                                    call_id=call.call_id,
                                    name=call.name,
                                    content="Tool execution cancelled.",
                                    is_error=True,
                                    error_code="CANCELLED",
                                )
                                raise
                            except Exception as exc:
                                outcome = ToolCallOutcome(
                                    call_id=call.call_id,
                                    name=call.name,
                                    content=f"Tool execution raised unhandled exception: {exc}",
                                    is_error=True,
                                    error_code="EXECUTION_EXCEPTION",
                                )
                            slots[idx] = outcome
                    finally:
                        slot_ready_events[idx].set()

                tasks = [asyncio.create_task(worker(i, c)) for i, c in enumerate(group)]

                # Stage 3: Contiguous Head-of-Line commit order (wake barriers on BaseException)
                try:
                    for idx in range(len(group)):
                        await slot_ready_events[idx].wait()
                        outcome = slots[idx]
                        if outcome is None:
                            outcome = ToolCallOutcome(
                                call_id=group[idx].call_id,
                                name=group[idx].name,
                                content="Slot outcome was missing.",
                                is_error=True,
                                error_code="INTERNAL_ERROR",
                            )
                        if commit_fn is not None:
                            res = commit_fn(outcome)
                            if inspect.isawaitable(res):
                                await res
                        all_outcomes.append(outcome)

                    await asyncio.gather(*tasks)
                except BaseException:
                    for ev in slot_ready_events:
                        ev.set()
                    for t in tasks:
                        if not t.done():
                            t.cancel()
                    await asyncio.gather(*tasks, return_exceptions=True)
                    raise
            else:
                # Serial execution for barrier calls or singletons
                for call in group:
                    if cancel_event is not None and cancel_event.is_set():
                        outcome = ToolCallOutcome(
                            call_id=call.call_id,
                            name=call.name,
                            content="Tool execution cancelled.",
                            is_error=True,
                            error_code="CANCELLED",
                        )
                    elif steered or (steering_check_fn is not None and steering_check_fn()):
                        steered = True
                        outcome = ToolCallOutcome(
                            call_id=call.call_id,
                            name=call.name,
                            content="Tool execution preempted by immediate steering directive.",
                            is_error=True,
                            error_code="STEERING_INTERRUPTED",
                        )
                    else:
                        try:
                            outcome = await execute_fn(call)
                        except Exception as exc:
                            outcome = ToolCallOutcome(
                                call_id=call.call_id,
                                name=call.name,
                                content=f"Tool execution raised unhandled exception: {exc}",
                                is_error=True,
                                error_code="EXECUTION_EXCEPTION",
                            )

                    if commit_fn is not None:
                        res = commit_fn(outcome)
                        if inspect.isawaitable(res):
                            await res
                    all_outcomes.append(outcome)

        return all_outcomes
