"""Phase P1 regression tests for small-model capacity, layered repair, headroom, and KV invariance."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any, Dict, List, Optional
from unittest.mock import AsyncMock

import pytest

from monika.application.agent.harness.unified_agent_loop import UnifiedAgentLoop
from monika.application.agent.startup_checks import StartupChecker
from monika.infrastructure.llm.cache_breakpoint_manager import CacheBreakpointManager
from monika.infrastructure.llm.prompt_tiers import (
    PromptCapacityTier,
    compile_system_prompt_for_capacity,
    filter_tool_schemas_for_capacity,
    resolve_prompt_capacity_tier,
    strip_cache_anchor_padding,
)
from monika.infrastructure.providers.capabilities import (
    resolve_effective_max_tokens,
    validate_role_token_headroom,
)
from monika.infrastructure.providers.gemini_provider import GeminiProvider
from monika.infrastructure.providers.ollama_provider import OllamaProvider
from monika.infrastructure.providers.openai_provider import OpenAIProvider


class _ScriptedThinkingClient:
    """Async tool-agent client stub tracking thinking_budget & per-turn tool/message calls."""

    def __init__(
        self,
        responses: List[Dict[str, Any]],
        *,
        provider: str = "gemini",
        model: str = "gemini-2.5-flash",
        thinking_level: str = "low",
        thinking_budget: int = 2048,
        max_tokens: int = 8192,
    ) -> None:
        self._responses = list(responses)
        self.provider = provider
        self.provider_name = provider
        self.model = model
        self.model_name = model
        self.thinking_level = thinking_level
        self.resolved_thinking_level = thinking_level.upper()
        self.thinking_budget = thinking_budget
        self.max_tokens = max_tokens
        self.calls: List[Dict[str, Any]] = []
        self.budget_history: List[int] = []
        self.saved_usage: List[Dict[str, Any]] = []

    def set_thinking_budget(self, budget: int) -> None:
        self.thinking_budget = budget
        self.budget_history.append(budget)

    async def _save_token_usage(self, **kwargs: Any) -> None:
        self.saved_usage.append(kwargs)

    async def run_tool_agent(
        self,
        messages: list,
        tools: list,
        system_prompt: Any,
        tool_choice: Optional[Any] = None,
    ) -> Dict[str, Any]:
        self.calls.append(
            {
                "messages": list(messages),
                "tools": [dict(t) for t in tools],
                "system_prompt": system_prompt,
                "tool_choice": tool_choice,
                "thinking_budget": self.thinking_budget,
            }
        )
        if not self._responses:
            return {"content": "complete", "tool_calls": [], "usage": {"input_tokens": 15, "output_tokens": 8}}
        return self._responses.pop(0)


class _SchemaToolExecutor:
    """Async executor exposing real schemas for coercion & validation tests."""

    def __init__(self, schemas: Dict[str, Dict[str, Any]], handler: Any) -> None:
        self._schemas = schemas
        self._handler = handler
        self.executed: List[tuple[str, Dict[str, Any]]] = []

    def get_tool_schema(self, tool_name: str) -> Optional[Dict[str, Any]]:
        return self._schemas.get(tool_name)

    async def execute(self, name: str, arguments: Dict[str, Any], session: Any = None) -> Any:
        self.executed.append((name, dict(arguments)))
        return await self._handler(name, arguments, session)


# ---------------------------------------------------------------------------
# P1.1 Prompt & Tool Capacity Tiering
# ---------------------------------------------------------------------------


def test_prompt_capacity_tier_classification_and_compaction_preserves_invariants():
    assert resolve_prompt_capacity_tier("openrouter/free", "openrouter") == PromptCapacityTier.COMPACT
    assert resolve_prompt_capacity_tier("qwen/qwen-2.5-72b-instruct:free", "openrouter") == PromptCapacityTier.COMPACT
    assert resolve_prompt_capacity_tier("qwen2.5:7b", "ollama") == PromptCapacityTier.COMPACT
    assert resolve_prompt_capacity_tier("claude-sonnet-4-5", "anthropic") == PromptCapacityTier.FULL

    verbose_middle = "\n".join(
        [f"Example narration line {i}: market chatter without critical rules." for i in range(450)]
    )
    core_prompt = (
        "=== ROLE DIRECTIVE ===\nYou are Monika Senior Quantitative Analyst.\n\n"
        f"{verbose_middle}\n"
        "MANDATORY: Every order must pass RiskGate and calculate_position_size with fail-closed stops.\n"
        "Verify numerical claims via execute_analysis_code and OutputVerifier before response.\n"
        "Use read_file before patching code. Stop-condition: submit_asset_analysis schema.\n"
        f"{verbose_middle}\n"
        "=== FINAL OUTPUT SCHEMA ===\nReturn strict JSON matching submit_asset_analysis."
    )
    padded = CacheBreakpointManager.pad_system_prompt_to_threshold(
        core_prompt, model_name="gemini-2.5-pro", provider_name="gemini"
    )
    assert len(padded) > 15000

    stripped = strip_cache_anchor_padding(padded)
    assert "CANONICAL SYSTEM GOVERNANCE" not in stripped

    compact = compile_system_prompt_for_capacity(
        padded,
        model_name="meta-llama/llama-3.3-70b-instruct:free",
        provider_name="openrouter",
    )
    assert len(compact) <= 10000
    assert "Monika Senior Quantitative Analyst" in compact
    assert "RiskGate" in compact
    assert "calculate_position_size" in compact
    assert "execute_analysis_code" in compact
    assert "OutputVerifier" in compact
    assert "read_file" in compact
    assert "FINAL OUTPUT SCHEMA" in compact


def test_filter_tool_schemas_caps_compact_models_preserving_essentials():
    tools = [{"name": f"extra_nonessential_tool_{i}", "description": "misc"} for i in range(25)]
    tools.extend(
        [
            {"name": "load_tool_category", "description": "loader"},
            {"name": "calculate_position_size", "description": "sizing"},
            {"name": "execute_analysis_code", "description": "sandbox"},
            {"name": "submit_asset_analysis", "description": "submit"},
        ]
    )

    capped = filter_tool_schemas_for_capacity(
        tools,
        model_name="qwen2.5:7b",
        provider_name="ollama",
        max_compact_tools=14,
    )
    assert len(capped) == 14
    names = {t["name"] for t in capped}
    assert {"load_tool_category", "calculate_position_size", "execute_analysis_code", "submit_asset_analysis"} <= names

    full_tools = filter_tool_schemas_for_capacity(
        tools,
        model_name="claude-sonnet-4-5",
        provider_name="anthropic",
        max_compact_tools=14,
    )
    assert len(full_tools) == len(tools)


@pytest.mark.asyncio
async def test_openai_chat_run_tool_agent_compiles_compact_prompt_and_caps_tools(monkeypatch):
    provider = OllamaProvider(
        model_name="qwen2.5:7b",
        thinking_level="medium",
        max_tokens=1024,
        settings={},
    )
    provider.set_thinking_budget(4096)
    captured: Dict[str, Any] = {}

    async def _fake_create(call_kwargs: Dict[str, Any]) -> SimpleNamespace:
        captured["kwargs"] = dict(call_kwargs)
        msg = SimpleNamespace(content="ok", tool_calls=[], reasoning_content=None)
        return SimpleNamespace(
            choices=[SimpleNamespace(message=msg, finish_reason="stop")],
            usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5),
            model="qwen2.5:7b",
        )

    monkeypatch.setattr(provider, "_create_chat_completion", _fake_create)
    tools = [{"name": f"filler_tool_{i}", "description": "x"} for i in range(20)] + [
        {
            "name": "calculate_position_size",
            "description": "size",
            "input_schema": {"type": "object", "properties": {}},
        },
        {"name": "load_tool_category", "description": "load", "input_schema": {"type": "object", "properties": {}}},
    ]
    heavy_prompt = "Role Directive: stay fail-closed with RiskGate.\n" + ("noise line\n" * 2000)

    await provider.run_tool_agent(
        messages=[{"role": "user", "content": "Analyze"}],
        tools=tools,
        system_prompt=heavy_prompt,
    )

    sent_sys = captured["kwargs"]["messages"][0]["content"]
    sent_tools = captured["kwargs"]["tools"]
    assert len(sent_sys) <= 10000
    assert "RiskGate" in sent_sys
    assert len(sent_tools) <= 14
    sent_names = {t["function"]["name"] for t in sent_tools}
    assert {"calculate_position_size", "load_tool_category"} <= sent_names
    assert captured["kwargs"]["max_tokens"] >= 4096 + 1024


# ---------------------------------------------------------------------------
# P1.2 & P1.4 UnifiedAgentLoop Pseudo-Tool, Coercion, Diagnostic Retry & KV
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_loop_repairs_xml_pseudo_tool_coerces_types_and_retries_diagnostic():
    history_schema = {
        "name": "get_price_history",
        "input_schema": {
            "type": "object",
            "properties": {
                "symbol": {"type": "string"},
                "timeframe": {"type": "string"},
            },
            "required": ["symbol"],
        },
    }
    sizing_schema = {
        "name": "calculate_position_size",
        "input_schema": {
            "type": "object",
            "properties": {
                "symbol": {"type": "string"},
                "entry_price": {"type": "number"},
                "stop_loss": {"type": "number"},
                "risk_pct": {"type": "number"},
            },
            "required": ["symbol", "entry_price", "stop_loss", "risk_pct"],
        },
    }
    submit_schema = {
        "name": "submit_asset_analysis",
        "input_schema": {
            "type": "object",
            "properties": {
                "decision": {"type": "string", "enum": ["BUY", "SELL", "HOLD"]},
                "confidence": {"type": "integer", "minimum": 0, "maximum": 100},
                "sl": {"type": "number"},
                "rationale": {"type": "string"},
            },
            "required": ["decision", "confidence", "sl", "rationale"],
        },
    }

    # Turn 1: XML pseudo-tool with namespace prefix + string numbers -> recovered, stripped, coerced!
    # Turn 2: Native market read satisfying ReadBeforeActGuard!
    # Turn 3: Native submit_asset_analysis missing required key -> SCHEMA_VALIDATION_ERROR + diagnostic_directive!
    # Turn 4: Corrected native call with string confidence -> coerced & succeeds cleanly!
    turns = [
        {
            "content": (
                '<tool_call name="tools.calculate_position_size()">'
                '{"symbol": "eurusd", "entry_price": "1.1000", "stop_loss": "1.0950", "risk_pct": "1.0"}'
                "</tool_call>"
            ),
            "tool_calls": [],
            "usage": {"input_tokens": 40, "output_tokens": 25},
        },
        {
            "content": "",
            "tool_calls": [
                {
                    "id": "call_read_hist",
                    "name": "get_price_history",
                    "arguments": {"symbol": "EURUSD", "timeframe": "H1"},
                }
            ],
            "usage": {"input_tokens": 40, "output_tokens": 18},
        },
        {
            "content": "",
            "tool_calls": [
                {
                    "id": "call_bad_submit",
                    "name": "submit_asset_analysis",
                    "arguments": {
                        "decision": "BUY",
                        "confidence": 82,
                        "rationale": "Initial summary omitting required stop loss.",
                    },
                }
            ],
            "usage": {"input_tokens": 45, "output_tokens": 20},
        },
        {
            "content": "",
            "tool_calls": [
                {
                    "id": "call_good_submit",
                    "name": "submit_asset_analysis",
                    "arguments": {
                        "decision": "BUY",
                        "confidence": "82",
                        "sl": "1.0950",
                        "rationale": "Bullish MSS confirmed with 1.0% risk sizing.",
                    },
                }
            ],
            "usage": {"input_tokens": 50, "output_tokens": 25},
        },
        {
            "content": "Analysis finalized cleanly.",
            "tool_calls": [],
            "usage": {"input_tokens": 20, "output_tokens": 10},
        },
    ]
    client = _ScriptedThinkingClient(turns, provider="openai", model="gpt-4o-mini", thinking_level="low")

    async def _handler(name: str, args: Dict[str, Any], _session: Any) -> Dict[str, Any]:
        if name == "calculate_position_size":
            return {"status": "ok", "lots": 0.2, "symbol": args["symbol"]}
        if name == "get_price_history":
            return {"status": "ok", "bars": [{"close": 1.1000}]}
        return {"status": "saved", "decision": args["decision"], "confidence": args["confidence"]}

    executor = _SchemaToolExecutor(
        {
            "get_price_history": history_schema,
            "calculate_position_size": sizing_schema,
            "submit_asset_analysis": submit_schema,
        },
        _handler,
    )
    loop = UnifiedAgentLoop(
        llm_client=client,
        tool_executor=executor,
        task_role="technical_analyst",
        require_approval=False,
    )

    result = await loop.run_loop(
        session=None,
        system_prompt="Technical analyst",
        messages=[{"role": "user", "content": "Analyze EURUSD H1"}],
        tools=[history_schema, sizing_schema, submit_schema],
        stage_name="per_asset_EURUSD",
        max_turns=7,
    )

    assert result.success is True
    assert executor.executed[0][0] == "calculate_position_size"
    sized_args = executor.executed[0][1]
    assert sized_args["symbol"] == "eurusd"
    assert sized_args["entry_price"] == 1.1 and isinstance(sized_args["entry_price"], float)
    assert sized_args["stop_loss"] == 1.095 and isinstance(sized_args["stop_loss"], float)
    assert sized_args["risk_pct"] == 1.0 and isinstance(sized_args["risk_pct"], float)
    assert executor.executed[1][0] == "get_price_history"
    assert executor.executed[2][0] == "submit_asset_analysis"
    assert executor.executed[2][1]["confidence"] == 82 and isinstance(executor.executed[2][1]["confidence"], int)

    # Verify Turn 3 produced structured SCHEMA_VALIDATION_ERROR with diagnostic_directive for Turn 4 self-correction
    turn4_msg_dump = json.dumps(client.calls[3]["messages"])
    assert "SCHEMA_VALIDATION_ERROR" in turn4_msg_dump or "schema_validation_error" in turn4_msg_dump
    assert "diagnostic_directive" in turn4_msg_dump

    # Thinking budget escalation happened after Turn 2 schema error and restored cleanly in finally
    assert any(b > 2048 for b in client.budget_history)
    assert client.thinking_budget == 2048
    assert client.thinking_level == "low"


@pytest.mark.asyncio
async def test_loop_repetition_guard_recovers_once_and_halts_on_three_strikes():
    repeated_phrase = "Repeating degenerate reasoning loop without calling any tool or finishing. " * 6
    recovery_client = _ScriptedThinkingClient(
        [
            {"content": repeated_phrase, "tool_calls": [], "usage": {"input_tokens": 20, "output_tokens": 50}},
            {
                "content": "Concise final summary completed.",
                "tool_calls": [],
                "usage": {"input_tokens": 20, "output_tokens": 8},
            },
        ]
    )
    loop_recover = UnifiedAgentLoop(llm_client=recovery_client, tool_executor=None, require_approval=False)
    res_recover = await loop_recover.run_loop(
        session=None,
        system_prompt="Assistant",
        messages=[{"role": "user", "content": "Summarize"}],
        tools=[],
        max_turns=4,
    )
    assert res_recover.success is True
    assert res_recover.final_text == "Concise final summary completed."
    turn2_dump = json.dumps(recovery_client.calls[1]["messages"])
    assert "repetition-guard" in turn2_dump

    halt_client = _ScriptedThinkingClient(
        [
            {"content": repeated_phrase, "tool_calls": [], "usage": {"input_tokens": 20, "output_tokens": 50}},
            {"content": repeated_phrase, "tool_calls": [], "usage": {"input_tokens": 20, "output_tokens": 50}},
            {"content": repeated_phrase, "tool_calls": [], "usage": {"input_tokens": 20, "output_tokens": 50}},
        ]
    )
    loop_halt = UnifiedAgentLoop(llm_client=halt_client, tool_executor=None, require_approval=False)
    res_halt = await loop_halt.run_loop(
        session=None,
        system_prompt="Assistant",
        messages=[{"role": "user", "content": "Summarize"}],
        tools=[],
        max_turns=5,
    )
    assert res_halt.success is False
    assert "RepetitionGuard" in str(res_halt.error)


# ---------------------------------------------------------------------------
# P1.3 Headroom Invariant, StartupValidator, Ollama Schema & Gemini Retry
# ---------------------------------------------------------------------------


def test_resolve_effective_max_tokens_and_startup_headroom_validator():
    # Regression guard: Tier 1 explicit settings max_tokens must NEVER bypass thinking headroom expansion!
    settings_conflict = {
        "llm": {
            "models": {"gemini-2.5-pro": {"max_tokens": 2048}},
            "task_roles": {
                "risk_gate_conservative": {
                    "primary": "gemini-2.5-pro",
                    "thinking": {"gemini": "max"},
                    "max_tokens": 2048,
                },
                "coding_agent": {
                    "primary": "gemini-2.5-pro",
                    "thinking": "high",
                    "max_tokens": 4096,
                },
            },
        }
    }
    eff = resolve_effective_max_tokens(
        model_name="gemini-2.5-pro",
        provider_name="gemini",
        requested_max_tokens=2048,
        thinking_budget=16000,
        thinking_level="max",
        settings=settings_conflict,
        min_answer_headroom=2048,
    )
    assert eff >= 16000 + 2048

    report = validate_role_token_headroom(settings_conflict)
    assert report["ok"] is True
    assert len(report["conflicts"]) == 2

    checker_warn = StartupChecker(settings_conflict)
    ok_warn, warns = checker_warn._check_token_headroom(strict=False)
    assert ok_warn is True
    assert len(warns) == 1

    checker_strict = StartupChecker(settings_conflict)
    ok_strict, _ = checker_strict._check_token_headroom(strict=True)
    assert ok_strict is False

    bad_settings = {"llm": {"task_roles": {"bad_role": {"max_tokens": 0, "thinking": "none"}}}}
    ok_bad, _ = StartupChecker(bad_settings)._check_token_headroom(strict=False)
    assert ok_bad is False


@pytest.mark.asyncio
async def test_ollama_provider_routes_constrained_format_while_keeping_keep_alive(monkeypatch):
    provider = OllamaProvider(model_name="qwen2.5:7b", settings={})
    captured_kwargs: Dict[str, Any] = {}

    async def _fake_completion(call_kwargs: Dict[str, Any]) -> SimpleNamespace:
        captured_kwargs["call"] = dict(call_kwargs)
        msg = SimpleNamespace(content='{"decision": "HOLD", "confidence": 65}', reasoning_content=None)
        return SimpleNamespace(
            choices=[SimpleNamespace(message=msg)],
            usage=SimpleNamespace(prompt_tokens=12, completion_tokens=8),
            model="qwen2.5:7b",
        )

    monkeypatch.setattr(provider, "_create_chat_completion", _fake_completion)
    schema = {
        "type": "object",
        "properties": {"decision": {"type": "string"}, "confidence": {"type": "integer"}},
        "required": ["decision", "confidence"],
    }
    res = await provider.generate_content(
        "System",
        "Analyze BTCUSD",
        response_schema=schema,
        temperature=0.0,
    )
    assert res == '{"decision": "HOLD", "confidence": 65}'
    call = captured_kwargs["call"]
    assert call["extra_body"]["keep_alive"] == "1h"
    assert call["extra_body"]["format"]["type"] == "object"
    assert call["response_format"]["type"] == "json_schema"


@pytest.mark.asyncio
async def test_openai_provider_generate_compiles_compact_prompt_for_free_models(monkeypatch):
    provider = OpenAIProvider(
        model="meta-llama/llama-3.3-70b-instruct:free",
        api_key="test-key",
        settings={},
    )
    provider.provider_name = "openrouter"
    provider.client = SimpleNamespace(base_url="https://openrouter.ai/api/v1")
    captured: Dict[str, Any] = {}

    async def _fake_completion(call_kwargs: Dict[str, Any]) -> SimpleNamespace:
        captured["call"] = dict(call_kwargs)
        msg = SimpleNamespace(content="summary ok", reasoning_content=None)
        return SimpleNamespace(
            choices=[SimpleNamespace(message=msg)],
            usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5),
            model="meta-llama/llama-3.3-70b-instruct:free",
        )

    monkeypatch.setattr(provider, "_create_chat_completion", _fake_completion)
    padded_sys = CacheBreakpointManager.pad_system_prompt_to_threshold(
        "=== ROLE DIRECTIVE ===\nBe concise and keep RiskGate active.\n" + ("pad filler\n" * 1500),
        model_name="gemini-2.5-pro",
        provider_name="gemini",
    )
    out = await provider.generate("Analyze ETH", system=padded_sys)
    assert out == "summary ok"
    sent_sys = captured["call"]["messages"][0]["content"]
    assert len(sent_sys) <= 10000
    assert "CANONICAL SYSTEM GOVERNANCE" not in sent_sys
    assert "RiskGate" in sent_sys


@pytest.mark.asyncio
async def test_gemini_thinking_budget_clamp_and_classify_json_diagnostic_retry(monkeypatch):
    client = GeminiProvider(model="gemini-2.5-flash", thinking_level="max", settings={}, free_api_keys=[])
    client.set_thinking_budget(16000)
    cfg = client._build_thinking_config(eff_max_tokens=4096)
    assert cfg is not None
    assert cfg["thinkingBudget"] <= 4096 - 1024

    prompts_seen: List[str] = []

    async def _fake_generate(prompt: str, **_kwargs: Any) -> Optional[str]:
        prompts_seen.append(prompt)
        if len(prompts_seen) == 1:
            return '{"decision": "BUY"}'  # Missing required "confidence"
        return '{"decision": "BUY", "confidence": 81}'

    monkeypatch.setattr(client, "generate", _fake_generate)
    schema = {
        "type": "object",
        "properties": {"decision": {"type": "string"}, "confidence": {"type": "integer"}},
        "required": ["decision", "confidence"],
    }
    parsed = await client.classify_json("Classify setup", system_prompt="Classifier", schema=schema)
    assert parsed == {"decision": "BUY", "confidence": 81}
    assert len(prompts_seen) == 2
    assert "[TURN FAILURE DIAGNOSTIC" in prompts_seen[1]

    # Transport outage returns None immediately without useless second retry
    client_down = GeminiProvider(model="gemini-2.5-flash", thinking_level="none", settings={}, free_api_keys=[])
    client_down.set_thinking_budget(0)
    gen_down = AsyncMock(return_value=None)
    monkeypatch.setattr(client_down, "generate", gen_down)
    assert await client_down.classify_json("Classify", schema=schema) is None
    assert gen_down.await_count == 1
