# ==============================================================================
# Package: monika.application.analysis.tools
# File: ptc_engine.py
# ==============================================================================

"""
Native Programmatic Tool Calling (PTC) Engine.
Provides:
1. Schema Hiding: Exposes only `run_code(code, description)` to the model.
2. Typed Python SDK Stubs: Renders registered tools as lightweight typed signatures for the system prompt.
3. Out-of-Process Execution: Governed by Win32 Job Objects (Windows) and process groups (POSIX).
4. Local IPC with Cryptographic Token Handshake and Deadlock Timeouts.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional, Set

from monika.application.analysis.tools.kernel.code_execution_rpc import PTCExecutor
from monika.application.analysis.tools.registry import ToolRegistry

logger = logging.getLogger("Monika.Application.Analysis.PTCEngine")


def get_ptc_tool_schema() -> Dict[str, Any]:
    """Single OpenAI-compatible tool schema exposed when PTC mode is active."""
    return {
        "type": "function",
        "function": {
            "name": "run_code",
            "description": (
                "Execute Python code in an isolated analytical sandbox with programmatic access "
                "to tools via the `tools` module. Print final results or metrics to stdout."
            ),
            "parameters": {
                "type": "object",
                "required": ["code"],
                "properties": {
                    "code": {
                        "type": "string",
                        "description": "Executable Python code utilizing `tools.<tool_name>(...)` calls.",
                    },
                    "description": {
                        "type": "string",
                        "description": "Brief 1-sentence description of the programmatic analytical task.",
                    },
                },
            },
        },
    }


def generate_typed_python_stubs(
    registry: Optional[ToolRegistry] = None,
    exempt_tools: Optional[Set[str]] = None,
) -> str:
    """
    Renders registered tools into a lightweight Typed Python SDK stub
    suitable for prompt injection in PTC mode.
    """
    reg = registry or ToolRegistry.get_instance()
    exempt = exempt_tools or {"run_code", "execute_code", "python"}
    stubs: List[str] = [
        "# ==============================================================================",
        "# Typed Python SDK — Programmatic Tool Calling Interface",
        "# Use `tools.<tool_name>(**kwargs)` to invoke any tool synchronously or asynchronously.",
        "# ==============================================================================",
        "class ToolsSDK:",
    ]

    tools = reg.get_available_tools()
    for t in sorted(tools, key=lambda x: x.name):
        if t.name in exempt:
            continue
        params_schema = t.parameters.get("properties", {}) if isinstance(t.parameters, dict) else {}
        param_list = ["self"]
        for p_name in params_schema.keys():
            param_list.append(f"{p_name}: Any = ...")

        sig = ", ".join(param_list)
        doc = t.description.strip().replace("\n", " ") if t.description else "No description"
        if len(doc) > 120:
            doc = doc[:117] + "..."

        stubs.append(f"    def {t.name}({sig}) -> dict:")
        stubs.append(f'        """{doc}"""')
        stubs.append("        ...")

    stubs.append("")
    stubs.append("tools = ToolsSDK()")
    return "\n".join(stubs)


class PTCEngine:
    """
    Programmatic Tool Calling Engine coordinating schema-hidden prompt assembly and out-of-process execution.
    """

    def __init__(self, tool_executor: Any, registry: Optional[ToolRegistry] = None, settings: Optional[dict] = None):
        self.registry = registry or ToolRegistry.get_instance()
        self.settings = settings or {}
        self.handler = PTCExecutor(tool_executor=tool_executor, settings=self.settings)

    def get_prompt_stubs(self) -> str:
        """Returns typed Python SDK stubs for system prompt injection."""
        return generate_typed_python_stubs(self.registry)

    def get_tool_schema(self) -> Dict[str, Any]:
        """Returns the single `run_code` tool schema."""
        return get_ptc_tool_schema()

    async def execute_code(self, code: str, allowed_tools: Optional[List[str]] = None) -> Dict[str, Any]:
        """
        Executes code in isolated subprocess with Win32 Job Object confinement
        and local tool RPC access.
        """
        return await self.handler.execute(code, allowed_tools=allowed_tools)


# Backward-compatibility alias
PTCEngineV2 = PTCEngine
