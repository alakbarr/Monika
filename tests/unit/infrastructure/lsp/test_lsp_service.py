# ==============================================================================
# File: tests/unit/infrastructure/lsp/test_lsp_service.py
# ==============================================================================

import asyncio
from pathlib import Path
import pytest

from monika.infrastructure.lsp.models import LspPosition, LspQueryResult, LspRange, path_to_uri, uri_to_path
from monika.infrastructure.lsp.coordinator import LspService


def test_uri_path_bidirectional_conversion(tmp_path: Path):
    test_file = tmp_path / "sample_module.py"
    test_file.write_text("x = 42\n", encoding="utf-8")

    uri = path_to_uri(test_file)
    assert uri.startswith("file://")
    assert "sample_module.py" in uri

    resolved_path = uri_to_path(uri)
    assert Path(resolved_path).resolve() == test_file.resolve()


def test_lsp_query_result_serialization():
    res = LspQueryResult(
        status="ok",
        operation="goToDefinition",
        server="pyright",
        locations=[
            {
                "uri": "file:///path/to/file.py",
                "path": "/path/to/file.py",
                "start_line": 10,
                "start_character": 5,
                "end_line": 10,
                "end_character": 15,
            }
        ],
        hover_text=None,
        details={"found": 1},
    )
    d = res.to_dict()
    assert d["status"] == "ok"
    assert d["server"] == "pyright"
    assert len(d["locations"]) == 1
    assert d["locations"][0]["start_line"] == 10


@pytest.mark.asyncio
async def test_python_ast_fallback_hover(tmp_path: Path):
    code = (
        "def calculate_alpha(returns: float, benchmark: float) -> float:\n"
        '    """Calculate Jensen alpha for portfolio performance."""\n'
        "    return returns - benchmark\n"
    )
    target_file = tmp_path / "alpha.py"
    target_file.write_text(code, encoding="utf-8")

    service = LspService(workspace_root=tmp_path)
    res = await service.query(
        operation="hover",
        file_path=target_file,
        line=1,
        character=10,  # on "calculate_alpha"
    )

    assert res.status == "ok"
    assert res.hover_text is not None
    assert "calculate_alpha" in res.hover_text
    assert "Jensen alpha" in res.hover_text
    await service.close()


@pytest.mark.asyncio
async def test_python_ast_fallback_definition(tmp_path: Path):
    code = 'class PortfolioRiskManager:\n    """Manages risk limits."""\n    pass\n\nmanager = PortfolioRiskManager()\n'
    target_file = tmp_path / "risk.py"
    target_file.write_text(code, encoding="utf-8")

    service = LspService(workspace_root=tmp_path)
    res = await service.query(
        operation="goToDefinition",
        file_path=target_file,
        line=5,
        character=15,  # on "PortfolioRiskManager"
    )

    assert res.status == "ok"
    assert len(res.locations) >= 1
    loc = res.locations[0]
    assert loc["start_line"] == 1
    assert Path(loc["path"]).resolve() == target_file.resolve()
    await service.close()


@pytest.mark.asyncio
async def test_python_ast_fallback_references(tmp_path: Path):
    code = "MY_CONSTANT = 100\nval1 = MY_CONSTANT + 1\nval2 = MY_CONSTANT * 2\n"
    target_file = tmp_path / "constants.py"
    target_file.write_text(code, encoding="utf-8")

    service = LspService(workspace_root=tmp_path)
    res = await service.query(
        operation="findReferences",
        file_path=target_file,
        line=1,
        character=5,  # on "MY_CONSTANT"
    )

    assert res.status == "ok"
    # Should find references on lines 1, 2, and 3
    assert len(res.locations) == 3
    lines_found = [loc["start_line"] for loc in res.locations]
    assert lines_found == [1, 2, 3]
    await service.close()


@pytest.mark.asyncio
async def test_nonexistent_file_returns_error(tmp_path: Path):
    service = LspService(workspace_root=tmp_path)
    res = await service.query(
        operation="hover",
        file_path=tmp_path / "ghost_file.py",
        line=1,
        character=1,
    )
    assert res.status == "error"
    assert "Target file not found" in (res.error or "")
    await service.close()
