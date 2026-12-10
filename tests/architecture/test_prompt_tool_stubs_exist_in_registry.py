"""Architecture contract test ensuring all prompt tool stubs exist in ToolExecutor registries."""

from __future__ import annotations

import re

from monika.application.analysis.prompt.prompt_agentic_builders import STAGE1_PHASED_DIRECTIVE
from monika.application.analysis.prompt.prompt_sections import STAGE2_TOOL_STUBS, TIER2_TOOL_STUBS
from monika.application.analysis.tools.executor import ToolExecutor
from monika.application.analysis.tools.tool_registry import default_registry
from monika.application.analysis.tools.tools_definitions import ALL_TOOLS
from monika.application.analysis.tools.unified_registry import unified_tool_registry


def _collect_all_registered_tools() -> set[str]:
    ToolExecutor(session=None, settings={})
    names: set[str] = {t["name"] for t in ALL_TOOLS if isinstance(t, dict) and t.get("name")}
    for reg_obj in (unified_tool_registry, default_registry):
        for attr in ("_tools", "_aliases", "tools", "aliases", "_handlers"):
            mapping = getattr(reg_obj, attr, None)
            if isinstance(mapping, dict):
                names.update(str(k) for k in mapping)
    for t in unified_tool_registry.get_tools():
        if getattr(t, "name", None):
            names.add(str(t.name))
    return names


def _extract_stub_tool_names(block: str) -> list[str]:
    ignore = {"parameter_schemas"}
    candidates = sorted(set(re.findall(r"\b[a-z][a-z0-9_]{3,}\b", block)))
    return [c for c in candidates if "_" in c and c not in ignore]


def test_tier2_tool_stubs_all_exist_in_registry() -> None:
    registered = _collect_all_registered_tools()
    missing = [t for t in _extract_stub_tool_names(TIER2_TOOL_STUBS) if t not in registered]
    assert not missing, f"Ghost tool stubs in TIER2_TOOL_STUBS: {missing}"


def test_stage2_tool_stubs_all_exist_in_registry() -> None:
    registered = _collect_all_registered_tools()
    missing = [t for t in _extract_stub_tool_names(STAGE2_TOOL_STUBS) if t not in registered]
    assert not missing, f"Ghost tool stubs in STAGE2_TOOL_STUBS: {missing}"


def test_stage1_phased_directive_tools_all_exist_in_registry() -> None:
    registered = _collect_all_registered_tools()
    backtick_tools = sorted(set(re.findall(r"`([a-z][a-z0-9_]+)`", STAGE1_PHASED_DIRECTIVE)))
    tool_calls = [t for t in backtick_tools if "_" in t and t != "spot_quotes"]
    missing = [t for t in tool_calls if t not in registered and unified_tool_registry.get_tool(t) is None]
    assert not missing, f"Ghost tools referenced in STAGE1_PHASED_DIRECTIVE: {missing}"
