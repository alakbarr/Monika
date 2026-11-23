# ==============================================================================
# File: tests/harness/test_functional_compatibility.py
# ==============================================================================

import os
import sys
import yaml
import pytest
import tempfile
from pathlib import Path
from typing import Dict, Any

from monika.application.plugins.engine.contract import PluginCategory
from monika.application.plugins.engine.context import PluginContext
from monika.application.plugins.engine.engine import PluginEngine, FunctionalPluginAdapter
from monika.core.container import ServiceContainer
from monika.core.primitives.event_bus import EventBus
from monika.application.analysis.prompt.prompt_section_registry import prompt_section_registry


@pytest.fixture
def plugin_service_container():
    c = ServiceContainer()
    c.register("config", {"trading": {"symbols": ["EURUSD"]}})
    c.register("event_bus", EventBus())
    return c


@pytest.mark.asyncio
async def test_register_functional_pattern(plugin_service_container):
    """Verify that a standard register(ctx) script entry point executes cleanly."""
    engine = PluginEngine(container=plugin_service_container, event_bus=plugin_service_container.get("event_bus"))

    called_hooks = []

    def script_register(ctx: PluginContext):
        async def on_pre_tool(tool_name: str, tool_args: Dict[str, Any]):
            called_hooks.append((tool_name, tool_args))

        ctx.register_hook("pre_tool_call", on_pre_tool)
        ctx.register_tool("script_calc", lambda a, b: a + b)
        ctx.register_system_prompt_section("after_memory", lambda: "SCRIPT_MEMORY_GUARD")

    adapter = FunctionalPluginAdapter(
        plugin_id="script_dummy_calc",
        name="Script Dummy Calc",
        register_fn=script_register,
        category=PluginCategory.MIDDLEWARE,
    )

    engine.register_plugin(adapter)
    assert "script_dummy_calc" in engine.plugins

    # Test hook execution
    await engine.manager.emit("pre_tool_call", tool_name="fetch_calendar", tool_args={"limit": 5})
    assert len(called_hooks) == 1
    assert called_hooks[0] == ("fetch_calendar", {"limit": 5})

    # Test tool execution
    res = await engine.manager.execute_tool("script_calc", a=10, b=25)
    assert res == 35

    # Test prompt section execution
    sections = prompt_section_registry.get_sections("after_memory")
    assert "SCRIPT_MEMORY_GUARD" in sections
