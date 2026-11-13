"""
Unit tests for Programmatic Tool Calling (PTC) execution (H2).
"""

import pytest
from unittest.mock import AsyncMock, MagicMock
from monika.application.analysis.tools.kernel.code_execution_rpc import PTCExecutor as PTCHandler
from monika.application.analysis.tools.ptc_engine import (
    PTCEngine,
    generate_typed_python_stubs,
    get_ptc_tool_schema,
)
from monika.application.analysis.tools.registry import ToolDefinition, ToolRegistry


@pytest.mark.asyncio
async def test_ptc_pure_python_execution():
    """H2: PTC executes pure Python calculations without tool calls."""
    mock_executor = MagicMock()
    handler = PTCHandler(tool_executor=mock_executor)

    code = """
x = 10
y = 32
print(f"Result={x + y}")
"""
    res = await handler.execute(code)
    assert res["status"] == "success"
    assert "Result=42" in res["stdout"]
    assert res["tool_calls_made"] == 0


@pytest.mark.asyncio
async def test_ptc_tool_rpc_invocation():
    """H2: Subprocess can invoke tools via TCP RPC bridge back to tool executor."""
    mock_executor = MagicMock()
    mock_executor.execute = AsyncMock(return_value={"symbol": "EURUSD", "close": 1.0850})

    handler = PTCHandler(tool_executor=mock_executor)

    code = """
resp = tools.call_tool("get_price_history", symbol="EURUSD")
print(f"Fetched price: {resp.get('close')}")
"""
    res = await handler.execute(code, allowed_tools=["get_price_history"])
    assert res["status"] == "success"
    assert "Fetched price: 1.085" in res["stdout"]
    assert res["tool_calls_made"] == 1
    mock_executor.execute.assert_called_once()


@pytest.mark.asyncio
async def test_ptc_syntax_error_handling():
    """H2: Python syntax error in agent script is handled cleanly without crashing."""
    mock_executor = MagicMock()
    handler = PTCHandler(tool_executor=mock_executor)

    code = "def bad_syntax(:"
    res = await handler.execute(code)
    assert res["status"] == "error"
    assert "SyntaxError" in res["stderr"] or "SyntaxError" in res["stdout"]


@pytest.mark.asyncio
async def test_ptc_env_sanitization_prevents_secret_leak(monkeypatch):
    """P0-11: Verify sensitive environment variables are stripped from subprocess env."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-sensitive-secret-token")
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://admin:supersecret@localhost/db")
    monkeypatch.setenv("MT5_PASSWORD", "super_secret_password")

    mock_executor = MagicMock()
    handler = PTCHandler(tool_executor=mock_executor)
    monkeypatch.setattr(handler, "_validate_code_ast", lambda c: (True, ""))

    code = """
import os
print("KEY=" + os.environ.get("ANTHROPIC_API_KEY", "NONE"))
print("DB=" + os.environ.get("DATABASE_URL", "NONE"))
print("MT5=" + os.environ.get("MT5_PASSWORD", "NONE"))
"""
    res = await handler.execute(code)
    assert res["status"] == "success"
    assert "KEY=NONE" in res["stdout"]
    assert "DB=NONE" in res["stdout"]
    assert "MT5=NONE" in res["stdout"]


@pytest.mark.asyncio
async def test_ptc_ast_security_blocks_forbidden_modules():
    """Verify AST security rejects malicious imports and calls before spawning."""
    mock_executor = MagicMock()
    handler = PTCHandler(tool_executor=mock_executor)

    # Test dangerous import
    code_import = "import subprocess\nsubprocess.run(['dir'])"
    res1 = await handler.execute(code_import)
    assert res1["status"] == "error"
    assert "SecurityViolation" in res1["stderr"]
    assert "subprocess" in res1["stderr"]

    # Test dangerous builtin
    code_eval = "x = eval('1 + 1')"
    res2 = await handler.execute(code_eval)
    assert res2["status"] == "error"
    assert "SecurityViolation" in res2["stderr"]
    assert "eval" in res2["stderr"]


def test_ptc_schema_and_typed_stubs_generation():
    """Verify single run_code schema generation and typed Python SDK stubs."""
    schema = get_ptc_tool_schema()
    assert schema["type"] == "function"
    assert schema["function"]["name"] == "run_code"
    assert "code" in schema["function"]["parameters"]["required"]

    registry = ToolRegistry()
    registry.register(
        ToolDefinition(
            name="query_market_depth",
            description="Query live L2 order book depth for a symbol.",
            handler=lambda **kwargs: {},
            parameters={
                "type": "object",
                "properties": {
                    "symbol": {"type": "string"},
                    "depth": {"type": "integer"},
                },
                "required": ["symbol"],
            },
        )
    )

    stubs = generate_typed_python_stubs(registry=registry)
    assert "class ToolsSDK:" in stubs
    assert "def query_market_depth(self, symbol: Any = ..., depth: Any = ...) -> dict:" in stubs
    assert "Query live L2 order book depth" in stubs
    assert "tools = ToolsSDK()" in stubs


@pytest.mark.asyncio
async def test_ptc_engine_execution_lifecycle():
    """Verify PTCEngine coordinates schema, stubs, and subprocess code execution."""
    mock_executor = MagicMock()
    registry = ToolRegistry()
    engine = PTCEngine(tool_executor=mock_executor, registry=registry)

    assert engine.get_tool_schema()["function"]["name"] == "run_code"
    stubs = engine.get_prompt_stubs()
    assert "class ToolsSDK:" in stubs

    res = await engine.execute_code("print('engine execution verified')")
    assert res["status"] == "success"
    assert "engine execution verified" in res["stdout"]
