# ==============================================================================
# File: analysis/tools/domain/lsp_tool.py
# ==============================================================================

"""
Language Server Protocol (LSP) Domain Tool.
Provides semantic code intelligence and navigation for the autonomous agent:
  - goToDefinition: Locate symbol declaration/definition across files.
  - findReferences: Find all usages and callers of a function, class, or symbol.
  - goToImplementation: Find concrete implementation of abstract classes or protocols.
  - hover: Retrieve symbol docstring, type signature, and documentation.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field

from monika.application.analysis.tools.unified_registry import unified_tool_registry
from monika.application.bootstrap import resolve_port
from monika.core.security.terminal_guard import assert_safe_read_path
from monika.domain.ports.tool_runtime_port import ToolRuntimePort

logger = logging.getLogger("TradingAgent.Tools.LspTool")


def get_lsp_service() -> Any:
    return resolve_port("tool_runtime_port", ToolRuntimePort).get_lsp_service()


class LspQueryInput(BaseModel):
    """Input parameters for Language Server Protocol code intelligence queries."""

    operation: Literal[
        "goToDefinition",
        "findReferences",
        "goToImplementation",
        "hover",
        "diagnostics",
        "documentSymbol",
        "workspaceSymbol",
    ] = Field(
        ...,
        description=(
            "Query operation: 'goToDefinition', 'findReferences', 'goToImplementation', "
            "'hover', 'diagnostics', 'documentSymbol', or 'workspaceSymbol'."
        ),
    )
    file_path: str = Field(
        ...,
        description="Relative or absolute path to the target source code file.",
    )
    line: int = Field(
        default=1,
        ge=1,
        description="1-based line number where the target symbol is positioned.",
    )
    character: int = Field(
        default=1,
        ge=1,
        description="1-based character column offset where the target symbol is positioned.",
    )
    query_symbol: str = Field(
        default="",
        description="Optional symbol query string for workspaceSymbol search.",
    )


@unified_tool_registry.register(
    name="lsp_query",
    category="DEVELOPMENT",
    input_model=LspQueryInput,
    defer_loading=True,
    input_examples=[
        {
            "operation": "goToDefinition",
            "file_path": "src/monika/domain/risk/risk_gate.py",
            "line": 42,
            "character": 15,
        },
        {
            "operation": "workspaceSymbol",
            "file_path": "src/monika/application/bootstrap.py",
            "query_symbol": "resolve_port",
        },
    ],
)
async def handle_lsp_query(
    params: LspQueryInput,
    context: Optional[Any] = None,
) -> str:
    """Execute semantic code navigation and type query via Language Server Protocol."""
    try:
        safe_file_path = assert_safe_read_path(params.file_path)
    except Exception as exc:
        return json.dumps({"status": "error", "error": f"Path access denied: {exc}", "locations": []})

    service = get_lsp_service()
    if params.query_symbol:
        res = await service.query(
            operation=params.operation,
            file_path=safe_file_path,
            line=params.line,
            character=params.character,
            query_symbol=params.query_symbol,
        )
    else:
        res = await service.query(
            operation=params.operation,
            file_path=safe_file_path,
            line=params.line,
            character=params.character,
        )
    return json.dumps(res.to_dict(), indent=2)
