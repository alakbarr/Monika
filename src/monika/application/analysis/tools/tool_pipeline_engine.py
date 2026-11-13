# ==============================================================================
# Package: monika.application.analysis.tools
# File: tool_pipeline_engine.py
# ==============================================================================

"""
Decoupled 3-Stage Tool Pipeline Interceptor Engine.
Provides modular Pre-Execute, Execute, and Post-Execute interceptors
with monotonic deny guards, barrier concurrency, and spillover handling.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Dict, List, Optional, Sequence, Set

from monika.application.agent.estop import is_estop_active
from monika.application.agent.harness.tool_repair import (
    coerce_tool_arguments,
    deep_repair_tool_arguments,
    repair_tool_arguments,
    repair_tool_name,
)
from monika.application.analysis.tools.registry import ToolRegistry
from monika.core.security.prompt_injection_scanner import PromptInjectionScanner

logger = logging.getLogger("Monika.Application.Analysis.ToolPipelineEngine")


@dataclass
class ToolPipelineContext:
    """Carries session, turn, execution tracking, and metadata across pipeline stages."""

    session_id: str = "default_session"
    turn: int = 1
    harness: Optional[Any] = None
    session: Optional[Any] = None
    executor: Optional[Any] = None
    registry: Optional[ToolRegistry] = None
    metadata: Dict[str, Any] = field(default_factory=dict)
    tool_calls_made: int = 0
    cancelled: bool = False


@dataclass
class ToolExecutionBlock:
    """Normalized specification for a single tool call."""

    id: str
    name: str
    arguments: Dict[str, Any]
    canonical_name: str = ""
    is_parallel_safe: bool = True
    pre_error: Optional[str] = None
    result: Optional[Any] = None
    is_error: bool = False
    duration_seconds: float = 0.0


# Interceptor Protocols
PreExecuteInterceptor = Callable[[ToolExecutionBlock, ToolPipelineContext], Awaitable[bool]]
PostExecuteInterceptor = Callable[[ToolExecutionBlock, ToolPipelineContext], Awaitable[None]]


class ToolPipelineEngine:
    """
    Decoupled 3-Stage Tool Execution Engine.
    Stage 1: Pre-Execute Interceptors (Guards, Schemas, ESTOP, Permissions)
    Stage 2: Execute Stage (Barrier Segments, Concurrency, asyncio.shield for broker calls)
    Stage 3: Post-Execute Interceptors (Spillover, Injections, Condensation, Formatting)
    """

    def __init__(self, registry: Optional[ToolRegistry] = None):
        self.registry = registry or ToolRegistry.get_instance()
        self._pre_interceptors: List[PreExecuteInterceptor] = []
        self._post_interceptors: List[PostExecuteInterceptor] = []
        self._register_default_interceptors()

    def add_pre_interceptor(self, interceptor: PreExecuteInterceptor) -> None:
        self._pre_interceptors.append(interceptor)

    def add_post_interceptor(self, interceptor: PostExecuteInterceptor) -> None:
        self._post_interceptors.append(interceptor)

    def _register_default_interceptors(self) -> None:
        """Register built-in stage 1 and stage 3 interceptors."""
        self._pre_interceptors.append(self._pre_estop_guard)
        self._pre_interceptors.append(self._pre_repair_and_coerce_arguments)
        self._post_interceptors.append(self._post_scan_injection)

    # -------------------------------------------------------------------------
    # Stage 1: Built-in Pre-Execute Interceptors
    # -------------------------------------------------------------------------
    async def _pre_estop_guard(self, block: ToolExecutionBlock, ctx: ToolPipelineContext) -> bool:
        """Reject execution if Emergency Stop (ESTOP) is active."""
        if is_estop_active():
            block.pre_error = "Execution halted: Emergency Stop (ESTOP) is active."
            block.is_error = True
            return False
        return True

    async def _pre_repair_and_coerce_arguments(self, block: ToolExecutionBlock, ctx: ToolPipelineContext) -> bool:
        """Heal malformed tool names and arguments."""
        block.canonical_name = repair_tool_name(block.name)
        if self.registry:
            block.canonical_name = self.registry.resolve_name(block.canonical_name)

        repaired_args = repair_tool_arguments(block.arguments)
        tool_def = self.registry.get(block.canonical_name) if self.registry else None
        schema = getattr(tool_def, "parameters", None) if tool_def else None

        if schema:
            repaired_args = coerce_tool_arguments(repaired_args, schema, default_symbol=None)
            deep_repair_tool_arguments(block.canonical_name, repaired_args, schema, error_msg="")

        block.arguments = repaired_args
        block.is_parallel_safe = self.registry.is_parallel_safe(block.canonical_name) if self.registry else True
        return True

    # -------------------------------------------------------------------------
    # Stage 3: Built-in Post-Execute Interceptors
    # -------------------------------------------------------------------------
    async def _post_scan_injection(self, block: ToolExecutionBlock, ctx: ToolPipelineContext) -> None:
        """Scan string results from external sources for prompt injection signatures."""
        if isinstance(block.result, str) and len(block.result) > 50:
            scan_res = PromptInjectionScanner.scan(block.result)
            if not scan_res.is_safe:
                logger.warning(
                    f"[ToolPipelineEngine] Suspicious prompt injection signature in result for '{block.canonical_name}': "
                    f"{scan_res.detected_patterns}"
                )

    # -------------------------------------------------------------------------
    # Core Pipeline Execution
    # -------------------------------------------------------------------------
    async def execute_batch(
        self,
        raw_tool_calls: Sequence[Dict[str, Any]],
        context: Optional[ToolPipelineContext] = None,
    ) -> List[Dict[str, Any]]:
        """
        Executes a batch of tool calls through the full 3-stage pipeline.
        Returns standard OpenAI/Anthropic compatible tool_result dictionaries.
        """
        ctx = context or ToolPipelineContext()
        blocks: List[ToolExecutionBlock] = []

        for tc in raw_tool_calls:
            call_id = str(tc.get("id") or f"call_{len(blocks)}")
            func = tc.get("function", {}) if "function" in tc else tc
            name = str(func.get("name") or tc.get("name") or "")
            raw_args = func.get("arguments", {}) if "arguments" in func else tc.get("args", {})
            if isinstance(raw_args, str):
                try:
                    import json

                    args = json.loads(raw_args)
                except Exception:
                    args = {"raw_text": raw_args}
            elif isinstance(raw_args, dict):
                args = dict(raw_args)
            else:
                args = {}

            blocks.append(ToolExecutionBlock(id=call_id, name=name, arguments=args))

        # Stage 1: Pre-Execute
        executable_blocks: List[ToolExecutionBlock] = []
        for block in blocks:
            can_proceed = True
            for pre_fn in self._pre_interceptors:
                try:
                    res = await pre_fn(block, ctx)
                    if not res:
                        can_proceed = False
                        break
                except Exception as exc:
                    logger.error(f"[ToolPipelineEngine] Pre-interceptor failed on '{block.name}': {exc}")
                    block.pre_error = f"Pre-execution check error: {exc}"
                    block.is_error = True
                    can_proceed = False
                    break

            if can_proceed:
                executable_blocks.append(block)
            else:
                block.result = {"error": block.pre_error or "Execution denied by pre-execute check."}
                block.is_error = True

        # Stage 2: Execute with Barrier Concurrency
        parallel_group: List[ToolExecutionBlock] = []
        for block in executable_blocks:
            if block.is_parallel_safe:
                parallel_group.append(block)
            else:
                # Barrier: Flush pending parallel executions first
                if parallel_group:
                    await self._execute_group(parallel_group, ctx, is_parallel=True)
                    parallel_group = []
                # Execute mutating/exclusive tool with barrier
                await self._execute_group([block], ctx, is_parallel=False)

        if parallel_group:
            await self._execute_group(parallel_group, ctx, is_parallel=True)

        # Stage 3: Post-Execute
        for block in blocks:
            for post_fn in self._post_interceptors:
                try:
                    await post_fn(block, ctx)
                except Exception as exc:
                    logger.error(f"[ToolPipelineEngine] Post-interceptor failed on '{block.name}': {exc}")

        # Format final tool result envelopes
        results: List[Dict[str, Any]] = []
        for block in blocks:
            content_val = block.result
            if not isinstance(content_val, str):
                try:
                    import json

                    content_val = json.dumps(content_val, default=str)
                except Exception:
                    content_val = str(content_val)

            results.append(
                {
                    "tool_call_id": block.id,
                    "role": "tool",
                    "name": block.canonical_name or block.name,
                    "content": content_val,
                    "is_error": block.is_error,
                }
            )

        ctx.tool_calls_made += len(blocks)
        return results

    async def _execute_group(
        self, blocks: List[ToolExecutionBlock], ctx: ToolPipelineContext, is_parallel: bool
    ) -> None:
        """Executes a slice of tool execution blocks concurrently or sequentially."""
        if not blocks:
            return

        if is_parallel and len(blocks) > 1:
            async with asyncio.TaskGroup() as tg:
                for b in blocks:
                    tg.create_task(self._execute_single_block(b, ctx))
        else:
            for b in blocks:
                await self._execute_single_block(b, ctx)

    async def _execute_single_block(self, block: ToolExecutionBlock, ctx: ToolPipelineContext) -> None:
        """Executes a single tool block against executor or registry with error recovery."""
        start_t = time.perf_counter()
        tool_name = block.canonical_name or block.name
        try:
            # Financial Shield: Wrap broker and risk lifecycle actions in asyncio.shield
            from monika.core.security.tool_classification import is_broker_write_tool

            is_broker_action = is_broker_write_tool(tool_name)

            coro = self._dispatch_tool_call(tool_name, block.arguments, ctx)
            if is_broker_action:
                block.result = await asyncio.shield(coro)
            else:
                block.result = await coro

            block.is_error = False
        except asyncio.CancelledError:
            logger.warning(f"[ToolPipelineEngine] Tool execution cancelled in flight: {tool_name}")
            block.result = {
                "error": "TOOL_CANCELLED_IN_FLIGHT",
                "message": f"Execution for tool '{tool_name}' was interrupted or cancelled while in flight.",
                "tool_name": tool_name,
            }
            block.is_error = True
            raise
        except Exception as exc:
            logger.error(f"[ToolPipelineEngine] Tool execution failed for '{tool_name}': {exc}")
            block.result = {"error": "EXECUTION_ERROR", "message": str(exc), "tool_name": tool_name}
            block.is_error = True
        finally:
            block.duration_seconds = time.perf_counter() - start_t

    async def _dispatch_tool_call(self, name: str, args: Dict[str, Any], ctx: ToolPipelineContext) -> Any:
        """Dispatches call via ctx.executor or directly via registry."""
        if ctx.executor is not None and hasattr(ctx.executor, "execute_tool"):
            if inspect.iscoroutinefunction(ctx.executor.execute_tool):
                return await ctx.executor.execute_tool(name, args)
            return await asyncio.to_thread(ctx.executor.execute_tool, name, args)

        tool = self.registry.get(name) if self.registry else None
        if tool is None:
            raise KeyError(f"Tool '{name}' is not registered.")

        if hasattr(tool, "execute"):
            if inspect.iscoroutinefunction(tool.execute):
                return await tool.execute(args, session=ctx.session, executor=ctx.executor)
            return await asyncio.to_thread(tool.execute, args, session=ctx.session, executor=ctx.executor)

        handler = getattr(tool, "handler", tool)
        if callable(handler):
            if inspect.iscoroutinefunction(handler):
                return await handler(args)
            return await asyncio.to_thread(handler, args)

        raise TypeError(f"Tool '{name}' handler is not callable.")
