# ==============================================================================
# File: tests/analysis/tools/test_unified_tooling.py
# ==============================================================================

"""
Unit Test Suite for Stage 4:
Canonical Parameter Coercion, UnifiedToolRegistry Decorator & Dispatch,
and 3-Tier Execution Sandboxing.
"""

import asyncio
import pytest
from pydantic import BaseModel, Field

from monika.application.agent.harness.tool_repair import coerce_tool_arguments
from monika.application.analysis.tools.environments.tier1_inprocess import Tier1InProcessEnvironment
from monika.application.analysis.tools.environments.tier2_kernel import Tier2HostKernelEnvironment
from monika.application.analysis.tools.environments.tier3_docker import Tier3DockerEnvironment
from monika.application.analysis.tools.unified_registry import UnifiedToolRegistry


# ==============================================================================
# 1. Parameter Coercion Tests
# ==============================================================================


def test_coercion_types():
    schema = {
        "type": "object",
        "properties": {
            "period": {"type": "integer", "default": 14},
            "use_filter": {"type": "boolean", "default": False},
            "config": {"type": "object"},
            "symbols": {"type": "array", "items": {"type": "string"}},
        },
    }

    raw = {
        "period": "20.0",
        "use_filter": "true",
        "config": '{"ema_len": 50}',
        "symbols": '["EURUSD", "GBPUSD", "XAUUSD"]',
    }

    coerced = coerce_tool_arguments(raw, schema)
    assert coerced["period"] == 20
    assert coerced["use_filter"] is True
    assert coerced["config"] == {"ema_len": 50}
    assert coerced["symbols"] == ["EURUSD", "GBPUSD", "XAUUSD"]


# ==============================================================================
# 2. Decorator & Registry Tests
# ==============================================================================


class _ComputeAtrArgs(BaseModel):
    """Calculate Average True Range for symbol."""

    symbol: str = Field(..., description="The trading ticker symbol.")
    period: int = Field(14, description="The lookback periods for smoothing.")


def test_unified_registry_decorator_and_schema():
    registry = UnifiedToolRegistry(load_builtins_on_demand=False)

    @registry.register(
        name="compute_atr",
        category="QUANT_TRADING",
        input_model=_ComputeAtrArgs,
    )
    def compute_atr_sample(args: _ComputeAtrArgs) -> float:
        return 0.0025

    entry = registry.get_tool("compute_atr")
    assert entry is not None
    assert entry.name == "compute_atr"
    assert entry.category == "QUANT_TRADING"

    # OpenAI schema test
    schema = entry.get_openai_schema()
    assert schema["type"] == "function"
    assert schema["function"]["name"] == "compute_atr"
    props = schema["function"]["parameters"]["properties"]
    assert "symbol" in props
    assert props["period"]["default"] == 14

    # Filter test
    filtered = registry.list_tools(category="QUANT_TRADING")
    assert [t.name for t in filtered] == ["compute_atr"]


# ==============================================================================
# 3. UnifiedToolRegistry Dispatch & Timeout Tests
# ==============================================================================


class _AsyncFetchArgs(BaseModel):
    val: int


class _SyncCalcArgs(BaseModel):
    a: int
    b: int


class _SlowArgs(BaseModel):
    pass


@pytest.mark.asyncio
async def test_unified_registry_dispatch_async_and_sync():
    registry = UnifiedToolRegistry(load_builtins_on_demand=False)

    @registry.register(name="async_fetch", category="CORE", input_model=_AsyncFetchArgs)
    async def async_fetch(args: _AsyncFetchArgs) -> int:
        await asyncio.sleep(0.01)
        return args.val * 2

    @registry.register(name="sync_calc", category="CORE", input_model=_SyncCalcArgs)
    def sync_calc(args: _SyncCalcArgs) -> int:
        return args.a + args.b

    res1 = await registry.dispatch("async_fetch", {"val": 10})
    assert "20" in res1

    res2 = await registry.dispatch("sync_calc", {"a": 5, "b": 15})
    assert "20" in res2


@pytest.mark.asyncio
async def test_unified_registry_timeout():
    registry = UnifiedToolRegistry(load_builtins_on_demand=False)

    @registry.register(name="slow_tool", category="CORE", input_model=_SlowArgs, timeout_seconds=0.1)
    async def slow_tool(args: _SlowArgs) -> str:
        await asyncio.sleep(0.5)
        return "done"

    res = await registry.dispatch("slow_tool", {})
    assert "timed out" in res.lower()


# ==============================================================================
# 4. 3-Tier Execution Sandbox Tests
# ==============================================================================


@pytest.mark.asyncio
async def test_tier1_inprocess_sandbox():
    env = Tier1InProcessEnvironment()
    assert env.is_available()

    # Valid quant computation
    code_valid = """
x = math.sqrt(256)
val = x * 2
print(f"Calculated: {val}")
"""
    outcome = await env.run_python_code(code_valid)
    assert outcome.exit_code == 0
    assert "Calculated: 32.0" in outcome.stdout

    # Security violation: explicit import
    code_import = "import os; print(os.name)"
    outcome_sec = await env.run_python_code(code_import)
    assert outcome_sec.exit_code != 0
    assert "Security Violation" in outcome_sec.stderr


@pytest.mark.asyncio
async def test_tier2_host_kernel_sandbox():
    env = Tier2HostKernelEnvironment()
    assert env.is_available()

    # Safe command
    outcome = await env.run_command("python -c \"print('Hello Monika Tier 2')\"")
    assert outcome.exit_code == 0
    assert "Hello Monika Tier 2" in outcome.stdout

    # Terminal Guard rejection
    outcome_blocked = await env.run_command("rm -rf /")
    assert outcome_blocked.exit_code == 126
    assert "Security Violation" in outcome_blocked.stderr


@pytest.mark.asyncio
async def test_tier3_docker_sandbox_fallback():
    from unittest.mock import patch

    with patch("shutil.which", return_value=None):
        # Default Zero-Trust contract: fail closed when Docker is unavailable
        env_closed = Tier3DockerEnvironment()
        closed_outcome = await env_closed.run_command("python -c \"print('Docker or Fallback')\"")
        assert closed_outcome.exit_code == -1

        # Explicit opt-in allow_fallback=True falls back cleanly to Tier 2
        env_fallback = Tier3DockerEnvironment(allow_fallback=True)
        outcome = await env_fallback.run_command("python -c \"print('Docker or Fallback')\"")
        assert outcome.exit_code == 0
        assert "Docker or Fallback" in outcome.stdout
