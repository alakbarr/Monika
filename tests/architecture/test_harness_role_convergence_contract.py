"""Regression tests for Fase 2 convergence: 4-block cutover, tool routing/LRU, ProfileApplicator, and deliverable write scope."""

from __future__ import annotations

from collections import deque
from pathlib import Path
from typing import Any, Dict, List
from unittest.mock import MagicMock

import pytest

from monika.application.agent.chat_tool_router import ChatToolRouter
from monika.application.agent.harness.unified_agent_loop import UnifiedAgentLoop
from monika.application.analysis.prompt.prompt_assembler import (
    PromptAssembler,
    build_stage1_agentic_prompt,
    build_stage2_agentic_prompt,
)
from monika.application.analysis.tools.definitions.groups import ALL_TOOLS, OPERATOR_INTERACTIVE_TOOLS
from monika.core.config.profile_applicator import ProfileApplicator
from monika.core.config.role_profiles import ROLE_CAPABILITY_PROFILES
from monika.infrastructure.providers.base_provider import BaseLLMClient


def _extract_tool_names(schemas: List[Dict[str, Any]]) -> List[str]:
    names: List[str] = []
    for item in schemas:
        if isinstance(item, dict):
            name = item.get("name") or (item.get("function") or {}).get("name")
            if isinstance(name, str) and name:
                names.append(name)
    return names


def test_stage1_and_stage2_four_block_cutover_and_kv_invariance() -> None:
    """Stage 1 and Stage 2 cut over to 4-block prompts with symbol invariance and volatile isolation."""
    assembler = PromptAssembler(settings={})

    sys_s1, usr_s1 = assembler.assemble_stage1_agentic(
        behavioral_alert="Repeated warning: verify yields before concluding.",
    )
    assert "MONIKA TRADING CONSTITUTION" in sys_s1
    assert "PHASE 1: Sovereign Yields" in sys_s1
    assert "PHASE 5: Synthesis & Decision Submission" in sys_s1
    assert "Central Banks Framework" in sys_s1 or "central_banks_framework" in sys_s1.lower()
    assert "Repeated warning: verify yields before concluding." not in sys_s1
    assert "Repeated warning: verify yields before concluding." in usr_s1
    assert "epistemic_verification_and_stopping_rubric" in usr_s1 or "SELF-CHECK" in usr_s1

    # Small / compact model gets progressive compact Stage 1 prompt with phases & submission preserved
    sys_s1_compact, _ = build_stage1_agentic_prompt(
        settings={},
        model_name="openrouter/qwen/qwen3-32b:free",
        provider_name="openrouter",
    )
    assert "PHASE 1:" in sys_s1_compact
    assert "submit_fundamental_brief" in sys_s1_compact
    assert len(sys_s1_compact) <= 10500

    # Stage 2 system_prompt must be byte-identical across all symbols (100% KV-cache invariance)
    sys_eur, usr_eur = assembler.assemble_stage2_agentic(symbol="EURUSD", cot_code="099741")
    sys_xau, usr_xau = build_stage2_agentic_prompt(settings={}, symbol="XAUUSD", cot_code="088691")
    assert sys_eur == sys_xau
    assert "Symbol: EURUSD" not in sys_eur
    assert "Symbol: XAUUSD" not in sys_xau
    assert "Symbol: EURUSD" in usr_eur
    assert "Symbol: XAUUSD" in usr_xau
    assert "=== SSoT RISK & QUANTITATIVE PARAMETERS ===" in usr_eur


@pytest.mark.asyncio
async def test_base_provider_run_agent_forwards_role_without_suppression(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify BaseLLMProvider._build_harness_instance forwards task_role and domain_profile to UnifiedAgentLoop."""
    import monika.application.agent.harness.unified_agent_loop as loop_mod

    captured: List[Dict[str, Any]] = []

    class _SpyLoop:
        def __init__(self, **kwargs: Any) -> None:
            captured.append(dict(kwargs))

        async def run_agent(self, **kwargs: Any) -> Dict[str, Any]:
            return {"success": True, "final_text": "ok"}

        async def run_agent_from_messages(self, **kwargs: Any) -> Dict[str, Any]:
            return {"success": True, "final_text": "ok"}

        async def run_loop(self, **kwargs: Any) -> Any:
            return MagicMock(final_text="ok")

    monkeypatch.setattr(loop_mod, "UnifiedAgentLoop", _SpyLoop)
    monkeypatch.setattr(BaseLLMClient, "_agent_harness_factory", _SpyLoop)

    class _MinimalProvider(BaseLLMClient):
        async def generate(self, prompt: str, system: str | None = None, **kwargs: Any) -> str:
            return "ok"

        async def classify_json(self, prompt: str, system: str | None = None, **kwargs: Any) -> Dict[str, Any]:
            return {"status": "ok"}

        async def run_tool_agent(
            self,
            system_prompt: str,
            user_message: str,
            tools: List[Dict[str, Any]],
            tool_executor: Any,
            **kwargs: Any,
        ) -> Any:
            return MagicMock(final_text="ok")

    client = _MinimalProvider(model="gemini-2.5-flash")
    await client.run_agent(
        session=None,
        system_prompt="sys",
        user_message="usr",
        tools=[],
        task_role="stage1_fundamental",
        domain_profile="trading",
    )
    await client.run_agent_from_messages(
        session=None,
        system_prompt="sys",
        messages=[{"role": "user", "content": "usr"}],
        tools=[],
        task_role="stage2_per_asset_primary",
        domain_profile="trading",
    )

    assert len(captured) == 2
    assert captured[0]["task_role"] == "stage1_fundamental"
    assert captured[0]["domain_profile"] == "trading"
    assert captured[1]["task_role"] == "stage2_per_asset_primary"
    assert captured[1]["domain_profile"] == "trading"

    monkeypatch.setattr(BaseLLMClient, "_agent_harness_factory", None)
    with pytest.raises(RuntimeError, match="Agent harness factory not registered"):
        await client.run_agent(
            session=None,
            system_prompt="sys",
            user_message="usr",
            tools=[],
            task_role="stage1_fundamental",
        )


def test_tool_definitions_deduplicated_and_compact_router_calibrated() -> None:
    """OPERATOR_INTERACTIVE_TOOLS has zero duplicates and ChatToolRouter COMPACT 8-tool slices include canonical cores."""
    interactive_names = _extract_tool_names(list(OPERATOR_INTERACTIVE_TOOLS))
    assert len(interactive_names) == len(set(interactive_names))
    all_names = _extract_tool_names(list(ALL_TOOLS))
    assert len(all_names) == len(set(all_names))

    router = ChatToolRouter(list(OPERATOR_INTERACTIVE_TOOLS))
    assert router.find_missing_referenced_tools() == []

    coding_tools = _extract_tool_names(
        router.route_tools_for_query("Refactor src/monika/main.py and run pytest", max_tools=8)
    )
    assert len(coding_tools) <= 8
    assert {"read_file", "apply_file_patch", "write_file", "terminal", "search_tools"}.issubset(set(coding_tools))
    # Never waste two slots on competing aliases
    assert not ("execute_code" in coding_tools and "execute_analysis_code" in coding_tools)
    assert not ("search_tools" in coding_tools and "tool_search" in coding_tools)

    mql5_tools = _extract_tool_names(
        router.route_tools_for_query("Perbaiki kode EA MQL5 OnTick dan compile MetaEditor", max_tools=8)
    )
    assert len(mql5_tools) <= 8
    assert "compile_mql5_ea" in mql5_tools

    cua_tools = _extract_tool_names(
        router.route_tools_for_query("Click the menu button on desktop application window", max_tools=8)
    )
    assert len(cua_tools) <= 8
    assert "computer_use" in cua_tools


def test_unified_agent_loop_dynamic_tool_lru_promotion_under_compact() -> None:
    """Under COMPACT budget, _promote_dynamic_tools_with_lru promotes newly loaded tools via LRU eviction."""
    llm = MagicMock()
    llm.model = "ollama:qwen3:8b"
    llm.provider = "ollama"
    loop = UnifiedAgentLoop(
        llm_client=llm,
        tool_executor=MagicMock(),
        settings={"max_compact_tools": 8},
        domain_profile="coding",
        task_role="coding_agent",
    )

    initial_names = [
        "load_tool_category",
        "read_file",
        "search_tools",
        "describe_tool",
        "helper_a",
        "helper_b",
        "helper_c",
        "helper_d",
    ]
    active_tools: List[Dict[str, Any]] = [{"name": n} for n in initial_names]
    active_set = set(initial_names)
    lru: deque[str] = deque()

    first_batch = [{"name": "calc_fib"}, {"name": "calc_ob"}]
    promoted_1 = loop._promote_dynamic_tools_with_lru(active_tools, active_set, first_batch, lru)
    assert _extract_tool_names(promoted_1) == ["calc_fib", "calc_ob"]
    assert len(active_tools) == 8
    active_names_1 = _extract_tool_names(active_tools)
    assert "calc_fib" in active_names_1 and "calc_ob" in active_names_1
    assert {"load_tool_category", "read_file", "search_tools", "describe_tool"}.issubset(set(active_names_1))
    assert active_set == set(active_names_1)

    # Mark calc_fib as more recently used than calc_ob
    lru.remove("calc_fib")
    lru.append("calc_fib")

    second_batch = [{"name": "calc_fvg"}]
    promoted_2 = loop._promote_dynamic_tools_with_lru(active_tools, active_set, second_batch, lru)
    assert len(promoted_2) == 1
    assert len(active_tools) == 8
    active_names_2 = _extract_tool_names(active_tools)
    # calc_ob (oldest dynamic LRU) evicted before calc_fib; protected core tools remain intact
    assert "calc_ob" not in active_names_2
    assert "calc_fib" in active_names_2
    assert "calc_fvg" in active_names_2
    assert {"load_tool_category", "read_file", "search_tools", "describe_tool"}.issubset(set(active_names_2))
    assert active_set == set(active_names_2)

    third_batch = [{"name": "calc_rr"}]
    promoted_3 = loop._promote_dynamic_tools_with_lru(active_tools, active_set, third_batch, lru)
    assert len(promoted_3) == 1
    assert len(active_tools) == 8
    active_names_3 = _extract_tool_names(active_tools)
    assert "calc_fib" not in active_names_3
    assert "calc_fvg" in active_names_3 and "calc_rr" in active_names_3


def test_profile_applicator_single_provider_never_targets_disabled_providers() -> None:
    """Single-provider configurations never route fallbacks to unconfigured providers."""
    for single in ("anthropic", "groq", "ollama"):
        provs = {
            k: (k == single)
            for k in (
                "gemini",
                "openrouter",
                "anthropic",
                "openai",
                "groq",
                "deepseek",
                "opencode",
                "ollama",
                "zai",
                "openai_compatible",
                "codex",
                "claude_agent",
                "9router",
            )
        }
        roles = ProfileApplicator.build_task_roles_config(
            profile_key="high_analysis_high_freq",
            available_providers=provs,
        )
        for role_name, cfg in roles.items():
            primary = str(cfg.get("primary") or "")
            fb = str(cfg.get("fallback_1") or cfg.get("fallback") or "")
            if single == "anthropic":
                assert primary.startswith("claude-"), f"{role_name} primary={primary} not Anthropic"
                assert fb.startswith("claude-"), f"{role_name} fallback={fb} not Anthropic"
            elif single == "groq":
                assert primary.startswith(("groq", "whisper")) or "llama" in primary or "gpt-oss" in primary, (
                    f"{role_name} primary={primary} not Groq"
                )
                assert not fb.startswith(("gemini", "claude-", "gpt-4", "gpt-5", "deepseek", "openrouter", "ollama"))
            elif single == "ollama":
                assert primary.startswith("ollama:"), f"{role_name} primary={primary} not Ollama"
                assert fb.startswith("ollama:"), f"{role_name} fallback={fb} not Ollama"


@pytest.mark.asyncio
async def test_role_capability_scoped_deliverable_write_vs_cron_block(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Research/interactive-chat roles may write deliverables only outside cron; trading/cron/src writes fail closed."""
    assert ROLE_CAPABILITY_PROFILES["report_synthesizer"].allow_deliverable_write is True
    assert ROLE_CAPABILITY_PROFILES["report_synthesizer"].allow_filesystem_write is False
    assert ROLE_CAPABILITY_PROFILES["deep_research_synthesizer"].allow_deliverable_write is True
    assert ROLE_CAPABILITY_PROFILES["chat_medium"].allow_deliverable_write is True
    assert ROLE_CAPABILITY_PROFILES["chat_deep"].allow_deliverable_write is True
    assert ROLE_CAPABILITY_PROFILES["chat_fast"].allow_deliverable_write is False
    assert ROLE_CAPABILITY_PROFILES["stage2_per_asset_primary"].allow_deliverable_write is False

    monkeypatch.setenv("MONIKA_WRITE_SAFE_ROOT", str(tmp_path))
    (tmp_path / "reports").mkdir()
    (tmp_path / "deliverables").mkdir()
    (tmp_path / "data" / "reports").mkdir(parents=True)
    (tmp_path / "src").mkdir()

    synth_loop = UnifiedAgentLoop(
        llm_client=MagicMock(),
        tool_executor=MagicMock(),
        domain_profile="research",
        task_role="report_synthesizer",
    )

    for ok_path in (
        tmp_path / "reports" / "macro_brief.md",
        tmp_path / "deliverables" / "memo.md",
        tmp_path / "data" / "reports" / "summary.md",
    ):
        res = await synth_loop._check_safety_fortress(
            call_id="c1",
            tool_name="write_file",
            arguments={"path": str(ok_path), "content": "# Deliverable\n"},
            effective_approval_cb=None,
            effective_require_approval=False,
            session_id="s1",
            guard_context={},
        )
        assert res is None, f"Expected deliverable write allowed for {ok_path}, got {res}"

    # Writing to workspace source directory must still fail closed
    blocked_src = await synth_loop._check_safety_fortress(
        call_id="c2",
        tool_name="write_file",
        arguments={"path": str(tmp_path / "src" / "app.py"), "content": "x = 1"},
        effective_approval_cb=None,
        effective_require_approval=False,
        session_id="s1",
        guard_context={},
    )
    assert blocked_src is not None and blocked_src.error_code == "ROLE_CAPABILITY_DENIED"

    # Writing inside autonomous cron must fail closed even in reports/
    blocked_cron = await synth_loop._check_safety_fortress(
        call_id="c3",
        tool_name="write_file",
        arguments={"path": str(tmp_path / "reports" / "cron_leak.md"), "content": "cron"},
        effective_approval_cb=None,
        effective_require_approval=False,
        session_id="s1",
        guard_context={"autonomous_cron": True},
    )
    assert blocked_cron is not None and blocked_cron.error_code == "ROLE_CAPABILITY_DENIED"

    # Non-deliverable interactive chat cannot write even into reports/ via write_file unless allow_deliverable_write=True
    tg_loop = UnifiedAgentLoop(
        llm_client=MagicMock(),
        tool_executor=MagicMock(),
        domain_profile="chat",
        task_role="chat_fast",
    )
    blocked_tg = await tg_loop._check_safety_fortress(
        call_id="c4",
        tool_name="write_file",
        arguments={"path": str(tmp_path / "reports" / "tg.md"), "content": "nope"},
        effective_approval_cb=None,
        effective_require_approval=False,
        session_id="s2",
        guard_context={},
    )
    assert blocked_tg is not None and blocked_tg.error_code == "ROLE_CAPABILITY_DENIED"
