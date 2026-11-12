# ==============================================================================
# File: tests/unit/application/analysis/test_lsp_tool.py
# ==============================================================================

import json
from pathlib import Path
import pytest

from monika.application.analysis.tools.domain.lsp_tool import LspQueryInput, handle_lsp_query
from monika.application.analysis.tools.unified_registry import unified_tool_registry


@pytest.mark.asyncio
async def test_lsp_tool_registered_in_registry():
    tool = unified_tool_registry.get_tool("lsp_query")
    assert tool is not None
    assert tool.category == "DEVELOPMENT"


@pytest.mark.asyncio
async def test_handle_lsp_query_definition(tmp_path: Path):
    source_file = tmp_path / "orders.py"
    source_file.write_text(
        "class OrderExecutionService:\n"
        "    def execute_order(self, symbol: str):\n"
        "        pass\n\n"
        "service = OrderExecutionService()\n",
        encoding="utf-8",
    )

    params = LspQueryInput(
        operation="goToDefinition",
        file_path=str(source_file),
        line=5,
        character=12,  # on "OrderExecutionService"
    )

    raw_json = await handle_lsp_query(params)
    data = json.loads(raw_json)

    assert data["status"] == "ok"
    assert data["operation"] == "goToDefinition"
    assert len(data["locations"]) >= 1
    assert data["locations"][0]["start_line"] == 1


@pytest.mark.asyncio
async def test_handle_lsp_query_hover(tmp_path: Path):
    source_file = tmp_path / "helpers.py"
    source_file.write_text(
        "def compute_pip_value(lot_size: float) -> float:\n"
        '    """Returns dollar value of a pip."""\n'
        "    return lot_size * 10.0\n",
        encoding="utf-8",
    )

    params = LspQueryInput(
        operation="hover",
        file_path=str(source_file),
        line=1,
        character=8,
    )

    raw_json = await handle_lsp_query(params)
    data = json.loads(raw_json)

    assert data["status"] == "ok"
    assert data["operation"] == "hover"
    assert "compute_pip_value" in data["hover_text"]
    assert "dollar value of a pip" in data["hover_text"]
