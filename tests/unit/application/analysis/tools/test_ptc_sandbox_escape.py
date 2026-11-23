# ==============================================================================
# Package: tests.security
# File: test_ptc_sandbox_escape.py
# ==============================================================================

"""
Security Tests: Programmatic Tool Calling (PTC) Sandbox Escape Defense.
Verifies that the AST sanitizer and execution closure reject:
1. Introspection and dynamic attribute access (getattr, setattr, vars, globals).
2. Dunder attribute traversal (__class__, __subclasses__, __bases__).
3. Forbidden modules and dangerous builtins.
"""

from __future__ import annotations

import pytest

from monika.application.analysis.tools.kernel.code_execution_rpc import (
    PTCExecutor,
)


@pytest.mark.parametrize(
    "snippet,expected_error",
    [
        ("globals()['os']", "globals"),
        ("locals()['__builtins__']", "locals"),
        ("getattr(x, 'read')", "getattr"),
        ("setattr(x, 'y', 1)", "setattr"),
        ("vars(dict)", "vars"),
        ("eval('1 + 1')", "eval"),
        ("exec('x = 1')", "exec"),
        ("open('secret.txt')", "open"),
        ("x.__class__", "__class__"),
        ("x.__subclasses__()", "__subclasses__"),
        ("x._secret", "_secret"),
    ],
)
def test_ptc_ast_validator_blocks_forbidden_constructs(snippet: str, expected_error: str) -> None:
    """Invariant: The AST validator must fail closed against escape vectors before execution."""
    executor = PTCExecutor()
    is_safe, err = executor._validate_code_ast(snippet)
    assert is_safe is False, f"Snippet '{snippet}' was unexpectedly marked safe!"
    assert expected_error in err, f"Expected '{expected_error}' in error message '{err}'"


@pytest.mark.asyncio
async def test_ptc_sandbox_execution_blocks_escape_attempts() -> None:
    """Invariant: Direct sandbox execution of malicious code returns security errors."""
    executor = PTCExecutor()
    res_globals = await executor.execute("x = globals()")
    assert res_globals.get("status") == "error"
    assert "globals" in str(res_globals.get("error", ""))

    res_dunder = await executor.execute("x = ().__class__.__bases__[0].__subclasses__()")
    assert res_dunder.get("status") == "error"
    err = str(res_dunder.get("error", ""))
    assert "__subclasses__" in err or "__class__" in err or "dangerous attribute" in err.lower()
