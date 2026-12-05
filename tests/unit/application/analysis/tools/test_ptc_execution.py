"""
Unit tests for Programmatic Tool Calling (PTC) execution (H2).
"""

import pytest
from unittest.mock import AsyncMock, MagicMock
from monika.application.analysis.tools.kernel.code_execution_rpc import PTCExecutor as PTCHandler
from monika.application.analysis.tools.tool_registry import ProgressiveToolRegistry
from monika.application.analysis.tools.unified_registry import unified_tool_registry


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
    """P0-11: Verify sensitive environment variables are stripped from subprocess env & runtime import blocked."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-sensitive-secret-token")
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://admin:supersecret@localhost/db")
    monkeypatch.setenv("MT5_PASSWORD", "super_secret_password")

    import subprocess

    captured_envs: list[dict[str, str]] = []
    orig_popen = subprocess.Popen

    def spy_popen(*args, **kwargs):
        if isinstance(kwargs.get("env"), dict):
            captured_envs.append(dict(kwargs["env"]))
        return orig_popen(*args, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", spy_popen)

    mock_executor = MagicMock()
    handler = PTCHandler(tool_executor=mock_executor)

    res_ok = await handler.execute("print('PTC_OK')")
    assert res_ok["status"] == "success"
    assert "PTC_OK" in res_ok["stdout"]
    assert captured_envs
    child_env = captured_envs[-1]
    assert "ANTHROPIC_API_KEY" not in child_env
    assert "DATABASE_URL" not in child_env
    assert "MT5_PASSWORD" not in child_env

    # Even if AST validation is bypassed, runtime sandbox bootstrap blocks `import os` fail-closed
    monkeypatch.setattr(handler, "_validate_code_ast", lambda c: (True, ""))
    res_bypass = await handler.execute("import os")
    assert res_bypass["status"] == "error"
    assert "Sandbox import denied" in res_bypass["stderr"]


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


def test_ptc_schema_and_progressive_registry_lookup():
    """Verify canonical execute_code schema and ProgressiveToolRegistry stub lookup."""
    entry = unified_tool_registry.get_tool("execute_code")
    assert entry is not None
    schema = entry.get_openai_schema()
    assert schema["type"] == "function"
    assert schema["function"]["name"] == "execute_code"
    assert "code" in schema["function"]["parameters"]["required"]

    prog = ProgressiveToolRegistry()
    stub = prog.get_stub_summary()
    assert "AVAILABLE TOOL CATEGORIES" in stub


@pytest.mark.asyncio
async def test_ptc_executor_execution_lifecycle():
    """Verify canonical PTCExecutor coordinates RPC server and subprocess execution."""
    mock_executor = MagicMock()
    executor = PTCHandler(tool_executor=mock_executor)

    res = await executor.execute("print('engine execution verified')")
    assert res["status"] == "success"
    assert "engine execution verified" in res["stdout"]
