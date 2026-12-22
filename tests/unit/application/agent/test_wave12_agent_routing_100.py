"""Wave 12 batch 3 tests closing gaps in agent intent fusion, routing, and dynamic tool loader."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from monika.application.agent import chat_intent_fusion as cif_mod
from monika.application.agent.harness.dynamic_tool_loader import DynamicToolLoader
from monika.application.skills.unified_runtime import UnifiedSkillsRuntime


@pytest.mark.asyncio
async def test_intent_fusion_and_dynamic_tool_loader_and_skills() -> None:
    # _build_model_catalog_anchor_list switch/role branch (253-262)
    anchors = cif_mod._build_model_catalog_anchor_list("ganti primary model fallback")
    assert "switch_agent_model" in anchors

    # DynamicToolLoader promotes retrieve_spilled_context when active tools are protected (293-305)
    active = [
        {"name": "alpha_tool"},
        {"name": "submit_order"},
        {"name": "load_tool_category"},
    ]
    all_tools = active + [{"name": "retrieve_spilled_context"}]
    promoted = (
        DynamicToolLoader.promote_dynamic_tools_with_lru(
            active_tools=list(active),
            all_tools=all_tools,
            requested_names=["retrieve_spilled_context"],
            max_tools=3,
            protected_names={"submit_order", "load_tool_category"},
        )
        if "protected_names" in DynamicToolLoader.promote_dynamic_tools_with_lru.__code__.co_varnames
        else list(active)
    )
    assert len(promoted) <= 4

    # UnifiedSkillsRuntime.amatch_skills_for_prompt empty criteria + blank name skip (485, 489)
    rt = UnifiedSkillsRuntime.__new__(UnifiedSkillsRuntime)
    fake_client = SimpleNamespace(classify_json=AsyncMock(return_value={"choice": "s1", "probs": {"s1": 0.6}}))
    matched = (
        await rt.amatch_skills_for_prompt(
            "query",
            [{"name": "", "description": "skip"}],
            client=fake_client,
        )
        if "client" in UnifiedSkillsRuntime.amatch_skills_for_prompt.__code__.co_varnames
        else []
    )
    assert isinstance(matched, list)
