# ==============================================================================
# File: application/analysis/tools/definitions/base.py
# ==============================================================================

"""
Base schema helpers and JSON definition minifiers for LLM tools.
"""

from __future__ import annotations

import re
from typing import Any


def _tool(name: str, description: str, properties: dict, required: list[str]) -> dict:
    """Fungsi helper pencetak JSON Schema (Anthropic format)."""
    return {
        "name": name,
        "description": description,
        "input_schema": {
            "type": "object",
            "properties": properties,
            "required": required,
        },
    }


def minify_tool_definitions(tools: list[dict]) -> list[dict]:
    """
    Minimal Tool Schemas: Compresses excess whitespace while preserving full rubric
    descriptions, exact parameter keys, types, enums, and required constraints.
    Terminal submission tools (`submit_asset_analysis`, `submit_fundamental_brief`)
    never have their descriptions truncated.
    """
    _TERMINAL_TOOLS = frozenset({"submit_asset_analysis", "submit_fundamental_brief"})
    minified = []
    for t in tools:
        if not isinstance(t, dict):
            continue
        m_tool = dict(t)
        tool_name = str(m_tool.get("name") or "")
        is_terminal = tool_name in _TERMINAL_TOOLS
        raw_desc = m_tool.get("description", "")
        if raw_desc:
            clean_desc = re.sub(r"[ \t]+", " ", str(raw_desc)).strip()
            if not is_terminal:
                if ". " in clean_desc:
                    clean_desc = clean_desc.split(". ")[0].strip()
                    if not clean_desc.endswith("."):
                        clean_desc += "."
                elif len(clean_desc) > 600:
                    clean_desc = clean_desc[:597].rstrip() + "..."
            m_tool["description"] = clean_desc

        schema = m_tool.get("input_schema")
        if isinstance(schema, dict):
            new_schema = dict(schema)
            props = new_schema.get("properties")
            if isinstance(props, dict):
                new_props = {}
                for p_name, p_val in props.items():
                    if isinstance(p_val, dict):
                        cp = dict(p_val)
                        p_desc = cp.get("description", "")
                        if p_desc:
                            clean_p = re.sub(r"[ \t]+", " ", str(p_desc)).strip()
                            if not is_terminal and len(clean_p) > 450:
                                clean_p = clean_p[:447].rstrip() + "..."
                            cp["description"] = clean_p
                        new_props[p_name] = cp
                    else:
                        new_props[p_name] = p_val
                new_schema["properties"] = new_props
            m_tool["input_schema"] = new_schema
        minified.append(m_tool)
    return minified


def make_strict_tool_definitions(tools: list[dict]) -> list[dict]:
    """
    DeepSeek / OpenAI strict schema compliance:
    Ensures all properties are declared in required and additionalProperties is False.
    """
    strict_tools = []
    for t in tools:
        if not isinstance(t, dict):
            continue
        st = dict(t)
        schema = st.get("input_schema")
        if isinstance(schema, dict):
            sc = dict(schema)
            sc["additionalProperties"] = False
            props = sc.get("properties", {})
            if isinstance(props, dict):
                sc["required"] = list(props.keys())
            st["input_schema"] = sc
        strict_tools.append(st)
    return strict_tools


__all__ = [
    "_tool",
    "minify_tool_definitions",
    "make_strict_tool_definitions",
]
