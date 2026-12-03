# ==============================================================================
# Package: monika.application.agent.harness
# File: tool_batch_executor.py
# ==============================================================================

"""
Tool Batch Executor & Persist-Before-Execute Barrier.
Provides:
- PersistBeforeExecuteBarrier: Invariant ensuring assistant turns and tool intents
  are durably written to storage before dispatching side-effecting operations.
- EStopGuardCheck: Evaluates emergency stop sentinel before dispatching tools.
- TurnToolRoundCoordinator: Coordinates tool execution, partitioning valid/invalid calls,
  executing parallel read tools and serial mutation tools.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import json
import logging
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

from monika.application.agent.estop import get_estop_details, is_estop_active
from monika.application.agent.harness.tool_scheduler import extract_media_blocks_from_tool_result

logger = logging.getLogger("TradingAgent.Agent.Harness.ToolBatchExecutor")


@dataclass
class ToolCallSpec:
    """Normalized tool call specification."""

    id: str
    name: str
    arguments: Dict[str, Any]
    raw_arguments: str = ""
    is_valid: bool = True
    error_message: Optional[str] = None


@dataclass
class ToolRoundVerdict:
    """Result of a single tool-calling round."""

    action: str  # "continue" | "break" | "return"
    tool_results: List[Dict[str, Any]] = field(default_factory=list)
    persistence_failed: bool = False
    halt_reason: Optional[str] = None
    terminal_response: Optional[str] = None


class PersistBeforeExecuteBarrier:
    """Invariant guard ensuring database/session persistence completes before tool execution."""

    @staticmethod
    async def persist_or_abort(
        persist_callback: Optional[Callable[[List[Dict[str, Any]]], Awaitable[bool]]],
        calls: List[ToolCallSpec],
        metadata: Optional[Dict[str, Any]] = None,
    ) -> Tuple[bool, Optional[str]]:
        if persist_callback is None:
            return True, None
        try:
            payload = [
                {
                    "role": "assistant",
                    "tool_calls": [
                        {"id": v.id, "type": "function", "function": {"name": v.name, "arguments": v.raw_arguments}}
                        for v in calls
                    ],
                    "metadata": metadata or {},
                }
            ]
            success = await persist_callback(payload)
            if not success:
                return False, "Persist-Before-Execute rejected by durable storage callback (returned False)."
            return True, None
        except Exception as exc:
            return False, f"Persist-Before-Execute raised exception: {exc}"


class EStopGuardCheck:
    """Checks emergency stop state before tool execution."""

    @staticmethod
    def is_active() -> Tuple[bool, Optional[str]]:
        if is_estop_active():
            details = get_estop_details() or {}
            reason = details.get("reason", "ESTOP active")
            return True, reason
        return False, None


class TurnToolRoundCoordinator:
    """Coordinates tool execution with strict persistence-before-execution guarantees."""

    def __init__(
        self,
        persist_callback: Optional[Callable[[List[Dict[str, Any]]], Awaitable[bool]]] = None,
        valid_tool_names: Optional[set[str]] = None,
    ):
        self.persist_callback = persist_callback
        self.valid_tool_names = valid_tool_names or set()

    def normalize_tool_calls(
        self,
        raw_tool_calls: List[Any],
    ) -> Tuple[List[ToolCallSpec], List[ToolCallSpec]]:
        """
        Normalizes, parses JSON, and partitions tool calls into (valid_calls, invalid_calls).
        Deduplicates identical calls in the same batch.
        """
        valid: List[ToolCallSpec] = []
        invalid: List[ToolCallSpec] = []
        seen_fingerprints: set[str] = set()

        for idx, tc in enumerate(raw_tool_calls):
            raw_id = getattr(tc, "id", None) or (tc.get("id") if isinstance(tc, dict) else None)
            call_id: str = str(raw_id) if raw_id else f"call_{idx}"
            func = getattr(tc, "function", None) or (tc.get("function") if isinstance(tc, dict) else tc)
            raw_n = getattr(func, "name", None) or (func.get("name") if isinstance(func, dict) else None)
            name: str = str(raw_n) if raw_n else str(tc)
            raw_args = getattr(func, "arguments", "") or (func.get("arguments", "") if isinstance(func, dict) else "")

            fingerprint = f"{name}:{raw_args}"
            if fingerprint in seen_fingerprints:
                logger.info(f"[TurnToolRound] Deduplicating identical tool call: {name}")
                spec = ToolCallSpec(
                    id=call_id,
                    name=name,
                    arguments={},
                    raw_arguments=str(raw_args),
                    is_valid=False,
                    error_message=f"Duplicate tool call '{name}' in same round; ignored to prevent redundant side effects.",
                )
                invalid.append(spec)
                continue
            seen_fingerprints.add(fingerprint)

            if self.valid_tool_names and name not in self.valid_tool_names:
                spec = ToolCallSpec(
                    id=call_id,
                    name=name,
                    arguments={},
                    raw_arguments=str(raw_args),
                    is_valid=False,
                    error_message=f"Unknown tool '{name}'. Valid tools: {sorted(list(self.valid_tool_names))[:10]}...",
                )
                invalid.append(spec)
                continue

            parsed_args: Dict[str, Any] = {}
            if isinstance(raw_args, dict):
                parsed_args = raw_args
            elif isinstance(raw_args, str) and raw_args.strip():
                try:
                    parsed_args = json.loads(raw_args)
                except Exception as e:
                    spec = ToolCallSpec(
                        id=call_id,
                        name=name,
                        arguments={},
                        raw_arguments=raw_args,
                        is_valid=False,
                        error_message=f"JSON argument parsing error: {e}",
                    )
                    invalid.append(spec)
                    continue

            valid.append(ToolCallSpec(id=call_id, name=name, arguments=parsed_args, raw_arguments=str(raw_args)))

        return valid, invalid

    async def execute_tool_round(
        self,
        raw_tool_calls: List[Any],
        tool_executor_fn: Callable[[str, Dict[str, Any]], Awaitable[Any]],
        assistant_turn_metadata: Optional[Dict[str, Any]] = None,
    ) -> ToolRoundVerdict:
        """Executes one tool-calling round adhering to Persist-Before-Execute invariant."""
        # 0. Check ESTOP
        estop_active, reason = EStopGuardCheck.is_active()
        if estop_active:
            logger.critical(f"[TurnToolRound] Tool execution HALTED: ESTOP is active ({reason}).")
            return ToolRoundVerdict(
                action="break",
                halt_reason=f"Emergency Stop (ESTOP) active: {reason}",
                terminal_response=f"[PERINGATAN] Tool execution halted: Emergency Stop is active ({reason}).",
            )

        # 1. Partition calls
        valid_calls, invalid_calls = self.normalize_tool_calls(raw_tool_calls)
        tool_results: List[Dict[str, Any]] = []

        for inv in invalid_calls:
            tool_results.append(
                {
                    "role": "tool",
                    "tool_call_id": inv.id,
                    "name": inv.name,
                    "content": json.dumps({"error": inv.error_message}),
                    "is_error": True,
                }
            )

        if not valid_calls and invalid_calls:
            return ToolRoundVerdict(action="continue", tool_results=tool_results)

        # 2. Persist Before Execute
        all_calls = valid_calls + invalid_calls
        persisted, err = await PersistBeforeExecuteBarrier.persist_or_abort(
            self.persist_callback, all_calls, assistant_turn_metadata
        )
        if not persisted:
            logger.error(f"[TurnToolRound] Persist-Before-Execute failed: {err}. Failing closed.")
            return ToolRoundVerdict(
                action="break",
                persistence_failed=True,
                halt_reason=err or "Persist-Before-Execute failed.",
            )

        # 3. Partition Read vs Mutation
        def _is_mutation_tool(name: str) -> bool:
            from monika.core.security.tool_classification import AUDITED_PARALLEL_SAFE_READ_TOOLS

            lower = name.lower()
            if lower in AUDITED_PARALLEL_SAFE_READ_TOOLS:
                return False
            mutation_verbs = (
                "execute",
                "cancel",
                "modify",
                "close",
                "kill",
                "place",
                "create",
                "delete",
                "remove",
                "update",
                "write",
                "set_",
                "submit",
                "trigger",
                "post_",
                "proposal",
            )
            if any(k in lower for k in mutation_verbs):
                return True
            read_prefixes = (
                "get_",
                "fetch_",
                "calc_",
                "calculate_",
                "read_",
                "inspect_",
                "check_",
                "list_",
                "scan_",
                "search_",
                "query_",
                "load_",
                "find_",
            )
            if any(lower.startswith(p) for p in read_prefixes):
                return False
            if any(k in lower for k in ("order", "trade")):
                return True
            return True

        read_calls = [c for c in valid_calls if not _is_mutation_tool(c.name)]
        mutation_calls = [c for c in valid_calls if _is_mutation_tool(c.name)]

        async def _exec_single(call: ToolCallSpec) -> Dict[str, Any]:
            try:
                logger.info(f"[TurnToolRound] Executing tool: {call.name} (call_id={call.id})")
                async with asyncio.timeout(60.0):
                    res = await tool_executor_fn(call.name, call.arguments)
                cleaned_res, media_blocks = extract_media_blocks_from_tool_result(res, tool_name=call.name)
                content_str = cleaned_res if isinstance(cleaned_res, str) else json.dumps(cleaned_res, default=str)
                result_item: Dict[str, Any] = {
                    "role": "tool",
                    "tool_call_id": call.id,
                    "name": call.name,
                    "content": content_str,
                    "is_error": False,
                }
                if media_blocks:
                    result_item["media_blocks"] = media_blocks
                return result_item
            except Exception as e:
                logger.error(f"[TurnToolRound] Error executing tool {call.name}: {e}", exc_info=True)
                return {
                    "role": "tool",
                    "tool_call_id": call.id,
                    "name": call.name,
                    "content": json.dumps({"error": f"Tool execution failed: {str(e)}"}),
                    "is_error": True,
                }

        # 3a. Parallel execution for read tools
        if read_calls:
            logger.debug(f"[TurnToolRound] Batching {len(read_calls)} read-only tools in parallel...")
            read_results = await asyncio.gather(*[_exec_single(c) for c in read_calls])
            tool_results.extend(read_results)

        # 3b. Strict serial execution for mutation tools with active ESTOP check
        for mut_call in mutation_calls:
            estop_active, reason = EStopGuardCheck.is_active()
            if estop_active:
                logger.critical(
                    f"[TurnToolRound] Emergency Stop (ESTOP) triggered mid-batch. Halting execution of '{mut_call.name}'."
                )
                tool_results.append(
                    {
                        "role": "tool",
                        "tool_call_id": mut_call.id,
                        "name": mut_call.name,
                        "content": json.dumps({"error": "Emergency Stop (ESTOP) active. Mutation blocked."}),
                        "is_error": True,
                    }
                )
                break
            mut_result = await _exec_single(mut_call)
            tool_results.append(mut_result)

        return ToolRoundVerdict(action="continue", tool_results=tool_results)


__all__ = [
    "EStopGuardCheck",
    "PersistBeforeExecuteBarrier",
    "ToolCallSpec",
    "ToolRoundVerdict",
    "TurnToolRoundCoordinator",
]
