"""Unit coverage for Wave 3E Batch D: opencode/*, openrouter/*, schema_normalizer, scrubber, structured_fallback."""

from __future__ import annotations

import asyncio
import sys
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from pydantic import BaseModel

from monika.infrastructure.llm.rate_limiting.http_retry import APIStatusError, RateLimitError
from monika.infrastructure.llm.rate_limiting.streaming import (
    StreamResult,
    StreamSafetyTimeoutError,
    StreamTimeoutError,
)
from monika.infrastructure.providers import openrouter_provider as or_facade
from monika.infrastructure.providers import schema_normalizer as sn
from monika.infrastructure.providers import structured_fallback as sf
from monika.infrastructure.providers.base_provider import MockBlock, MockResponse
from monika.infrastructure.providers.capabilities import headroom_already_resolved
from monika.infrastructure.providers.opencode import alt_transports as oc_alt
from monika.infrastructure.providers.opencode import models as oc_models
from monika.infrastructure.providers.opencode import openai_transports as oc_oai
from monika.infrastructure.providers.opencode import wire_formatters as oc_wire
from monika.infrastructure.providers.opencode.client import OpenCodeProvider, _close_task_done_cb
from monika.infrastructure.providers.openrouter import routing as or_routing
from monika.infrastructure.providers.openrouter.client import OpenRouterProvider
from monika.infrastructure.providers.streaming_think_scrubber import StreamingThinkScrubber


class _SampleModel(BaseModel):
    a: str
    b: int


def test_schema_normalizer_scrubber_and_opencode_models(monkeypatch: pytest.MonkeyPatch) -> None:
    # schema_normalizer: inline_json_refs & ToolSchemaNormalizer
    assert sn.inline_json_refs("scalar") == "scalar"
    raw_schema = {
        "$defs": {
            "Node": {"type": "object", "properties": {"next": {"$ref": "#/$defs/Node"}, "d": None, "default": None}}
        },
        "definitions": {"Leaf": {"type": "string", "default": None}},
        "properties": {
            "n": {"$ref": "#/$defs/Node", "description": "head"},
            "l": {"$ref": "#/definitions/Leaf"},
            "u": {"$ref": "#/$defs/Missing", "type": "integer"},
            "u_empty": {"$ref": "#/$defs/Missing"},
            "arr": [{"$ref": "#/definitions/Leaf"}, "scalar"],
        },
        "default": None,
    }
    inlined = sn.inline_json_refs(raw_schema)
    assert "default" not in inlined and inlined["properties"]["u_empty"] == {"type": "object"}

    canon_inst = sn.CanonicalToolSchema(name="c1", description="d", parameters={"type": "object"})
    assert sn.ToolSchemaNormalizer.normalize_tool(canon_inst) is canon_inst
    assert sn.ToolSchemaNormalizer.normalize_tool("non-dict") is None
    assert sn.ToolSchemaNormalizer.normalize_tool({"type": "function", "function": {"name": ""}}) is None
    assert sn.ToolSchemaNormalizer.normalize_tool({"name": "", "input_schema": {}}) is None
    assert sn.ToolSchemaNormalizer.normalize_tool({"tool": "alt_t", "parameters": "bad"}) is not None
    assert sn.ToolSchemaNormalizer.normalize_tool({"name": ""}) is None
    assert sn.ToolSchemaNormalizer.to_openai([]) == []
    oai_t = sn.ToolSchemaNormalizer.to_openai(
        ["non-dict", canon_inst, {"type": "function", "function": {"name": "b"}}, {"name": "a", "input_schema": {}}],
        supports_cache_control=True,
    )
    assert oai_t[-1]["cache_control"] == {"type": "ephemeral"}
    assert len(sn.ToolSchemaNormalizer.to_anthropic([canon_inst])) == 1
    assert sn.ToolSchemaNormalizer.to_gemini([]) == []
    assert "functionDeclarations" in sn.ToolSchemaNormalizer.to_gemini([canon_inst])[0]

    # StreamingThinkScrubber partial tags, finalize inside/outside think, flush, scrub_text
    sc = StreamingThinkScrubber()
    assert sc.feed_chunk("") == ("", "")
    assert sc.feed_chunk("<th") == ("", "")
    assert sc.feed_chunk("ink>") == ("", "")
    assert sc.feed_chunk("a</th") == ("", "a")
    assert sc.feed_chunk("ink>") == ("", "")
    assert sc.feed_chunk("pre <thi") == ("pre ", "")
    assert sc.feed_chunk("nk>secret</th") == ("", "secret")
    assert sc.feed_chunk("ink>post<thought>more</tho") == ("post", "more")
    fc, ft = sc.finalize()
    assert ft == "</tho"
    assert sc.flush() == ""
    sc2 = StreamingThinkScrubber()
    sc2.feed_chunk("abc<th")
    assert sc2.flush() == "<th" and sc2.total_content == "abc<th"
    c_all, t_all = StreamingThinkScrubber.scrub_text("pre <reasoning>inner</reasoning> ans")
    assert c_all == "pre  ans" and t_all == "inner"

    # opencode/models.py
    assert oc_models.make_opencode_session_id().startswith("ses_")
    assert oc_models.make_opencode_request_id().startswith("msg_")
    assert oc_models.normalize_opencode_root("", "zen") == oc_models.DEFAULT_OPENCODE_ZEN_ROOT
    assert oc_models.normalize_opencode_root("", "go") == oc_models.DEFAULT_OPENCODE_GO_ROOT
    assert (
        oc_models.normalize_opencode_root("https://opencode.ai/inference/go/openai/v1/", "go")
        == oc_models.DEFAULT_OPENCODE_GO_ROOT
    )
    assert oc_models.normalize_opencode_root("https://custom.example/root", "go") == "https://custom.example/root"

    assert oc_models.resolve_opencode_model("oc:gemini-4-argon-contributor")[1].dialect == "generate-content"
    assert oc_models.resolve_opencode_model("gemini-x")[1].dialect == "generate-content"
    assert oc_models.resolve_opencode_model("claude-x")[1].dialect == "messages"
    assert oc_models.resolve_opencode_model("gpt-x")[1].dialect == "responses"
    assert oc_models.resolve_opencode_model("unknown-x")[1].dialect == "chat-completions"

    sp_all = oc_models.OpenCodeModelSpec(
        dialect="chat-completions", supported_tool_choices=("auto", "none", "required", "tool")
    )
    sp_req = oc_models.OpenCodeModelSpec(dialect="chat-completions", supported_tool_choices=("auto", "required"))
    sp_auto = oc_models.OpenCodeModelSpec(dialect="chat-completions", supported_tool_choices=("auto",))
    sp_empty = oc_models.OpenCodeModelSpec(dialect="chat-completions", supported_tool_choices=())
    assert oc_models.clamp_tool_choice(sp_empty, "auto", True) is None
    assert oc_models.clamp_tool_choice(sp_all, {"type": "function"}, True) == {"type": "function"}
    assert oc_models.clamp_tool_choice(sp_req, {"type": "function"}, True) == "required"
    assert oc_models.clamp_tool_choice(sp_auto, {"type": "function"}, True) == "auto"
    assert oc_models.clamp_tool_choice(sp_all, "none", True) == "none"
    assert oc_models.clamp_tool_choice(sp_auto, "required", True) == "auto"
    assert oc_models.clamp_tool_choice(sp_auto, "custom_fn", True) == "auto"

    sp_r = oc_models.OpenCodeModelSpec(dialect="chat-completions", reasoning_efforts=("low", "high"))
    assert oc_models.clamp_reasoning_effort(sp_r, "none", None) is None
    assert oc_models.clamp_reasoning_effort(sp_r, "high", "high") == "high"
    assert oc_models.clamp_reasoning_effort(sp_r, "medium", "medium") == "low"
    assert (
        oc_models.clamp_reasoning_effort(
            oc_models.OpenCodeModelSpec(dialect="chat-completions", reasoning_efforts=("xhigh",)), "none", "minimal"
        )
        == "xhigh"
    )

    with monkeypatch.context() as mp:
        mp.setattr("monika.infrastructure.providers.opencode.models.is_paid_model", lambda *_a, **_kw: False)
        assert oc_models.compute_cost_telemetry("m", "go", True, {}) == (False, 0.0, "opencode_free")
        assert oc_models.compute_cost_telemetry("m", "go", False, {}) == (False, 0.0, "opencode_go_sub")
        mp.setattr("monika.infrastructure.providers.opencode.models.is_paid_model", lambda *_a, **_kw: True)
        assert (
            oc_models.compute_cost_telemetry("m", "zen", False, {"cost": 0.1, "billing_source": "balance"})[2]
            == "opencode_zen_balance"
        )
        assert (
            oc_models.compute_cost_telemetry("m", "zen", False, {"cost": "bad", "billing_source": "balance"})[2]
            == "opencode_zen_estimate"
        )
        assert (
            oc_models.compute_cost_telemetry("m", "zen", False, SimpleNamespace(cost=0.2, billing_source="other"))[2]
            == "opencode_zen_reported"
        )
        assert (
            oc_models.compute_cost_telemetry("m", "zen", False, SimpleNamespace(cost="bad", billing_source="other"))[2]
            == "opencode_zen_estimate"
        )
        assert oc_models.compute_cost_telemetry("m", "zen", False, {})[2] == "opencode_zen_estimate"

    oc_sync_k = OpenCodeProvider("unknown-x", api_key="k1", settings={})
    oc_sync_k.client = SimpleNamespace(close=lambda: None)
    oc_sync_k.set_api_key("k2")

    # openrouter routing & cooldowns & OpenRouterProvider
    try:
        OpenRouterProvider.reset_cooldowns()
        OpenRouterProvider._client_pool.clear()

        for mod in (
            "deepseek/x",
            "anthropic/c",
            "google/gemini",
            "z-ai/glm",
            "minimax/m",
            "qwen/q",
            "meta-llama/l",
            "unknown/other",
        ):
            p_stub = SimpleNamespace(
                model=mod,
                is_free=False,
                settings={"llm": {"providers": {"openrouter": {"enforce_thinking_floor": True}}}},
                thinking_level="high",
                thinking_budget=8192,
                _get_session_affinity_headers=lambda: {"X-Session-ID": "aff"},
            )
            kw: dict[str, Any] = {"max_tokens": 1000} if mod == "deepseek/x" else {}
            with headroom_already_resolved():
                or_routing.apply_reasoning_params(p_stub, kw)
            assert "provider" in kw["extra_body"] and kw["max_tokens"] > 0

        or_routing.apply_reasoning_params(
            SimpleNamespace(
                model="unknown/other",
                is_free=False,
                settings={},
                thinking_level="high",
                thinking_budget=1024,
                _get_session_affinity_headers=lambda: {},
            ),
            {"extra_body": "bad", "extra_headers": "bad"},
        )
        p_free_stub = SimpleNamespace(
            model="free-m",
            is_free=True,
            settings={"llm": {"providers": {"openrouter": {"order": ["Together"], "enforce_thinking_floor": False}}}},
            thinking_level="high",
            thinking_budget=1024,
            session_id="s1",
            _get_session_affinity_headers=lambda: {},
        )
        kw_f: dict[str, Any] = {"max_tokens": 500, "extra_body": {"reasoning": {"effort": "high"}}}
        or_routing.apply_reasoning_params(p_free_stub, kw_f)
        or_routing.apply_reasoning_params(p_free_stub, kw_f, thinking_level_override="none")
        or_routing.apply_reasoning_params(p_free_stub, {"extra_body": {}}, thinking_level_override="none")
        assert "reasoning" not in kw_f["extra_body"]

        # handle_rate_limit_error & raise_from_openrouter_error
        with monkeypatch.context() as mp:
            mp.setattr("monika.infrastructure.providers.openrouter.routing.get_all_keys", lambda: ["", "k1"])
            assert (
                or_routing.handle_rate_limit_error(
                    OpenRouterProvider, "k2", RuntimeError("upstream 502"), "gen", model="m"
                )
                is False
            )
            assert (
                or_routing.handle_rate_limit_error(
                    OpenRouterProvider, "k2", RuntimeError("upstream 502"), "gen", model=None
                )
                is False
            )
            mp.setattr("monika.infrastructure.providers.openrouter.routing.get_all_keys", lambda: [])
            assert (
                or_routing.handle_rate_limit_error(
                    OpenRouterProvider, "", RuntimeError("upstream 502"), "gen", model=None
                )
                is False
            )
        assert (
            or_routing.handle_rate_limit_error(
                OpenRouterProvider, "k1", RuntimeError("requests per day"), "gen", model="m"
            )
            is True
        )
        assert (
            or_routing.handle_rate_limit_error(
                OpenRouterProvider, "k1", RuntimeError("requests per day"), "gen", model=None
            )
            is True
        )
        assert (
            or_routing.handle_rate_limit_error(
                OpenRouterProvider, "k1", RuntimeError("402 insufficient credits"), "gen", model="m:free"
            )
            is True
        )
        assert (
            or_routing.handle_rate_limit_error(
                OpenRouterProvider, "k1", RuntimeError("402 insufficient credits"), "gen", model=None
            )
            is False
        )
        assert (
            or_routing.handle_rate_limit_error(
                OpenRouterProvider, "k1", RuntimeError("429 try again in 4.0s"), "gen", model="m"
            )
            is True
        )
        assert (
            or_routing.handle_rate_limit_error(
                OpenRouterProvider, "k1", RuntimeError("429 try again in ..s"), "gen", model=None
            )
            is True
        )
        assert (
            or_routing.handle_rate_limit_error(OpenRouterProvider, "k1", RuntimeError("429 burst"), "gen", model="m")
            is True
        )

        for exc_in, exp_st in (
            (RateLimitError("429"), 429),
            (RuntimeError("rate limit"), 429),
            (RuntimeError("402 insufficient credits"), 402),
            (RuntimeError("502 bad gateway"), 502),
            (RuntimeError("529 overloaded"), 529),
            (RuntimeError("other"), 503),
        ):
            with pytest.raises((RateLimitError, APIStatusError)) as ei:
                or_routing.raise_from_openrouter_error(exc_in, str(exc_in).lower())
            assert ei.value.status == exp_st

        # OpenRouterProvider key selection, set_thinking_budget, cooldown reset/status
        monkeypatch.setattr("monika.infrastructure.providers.openrouter.client.get_paid_key", lambda: "pk-env")
        monkeypatch.setattr("monika.infrastructure.providers.openrouter.client.get_free_keys", lambda: ["fk1", "fk2"])
        monkeypatch.setattr(
            "monika.infrastructure.providers.openrouter.client.get_all_keys", lambda: ["fk1", "fk2", "pk-env"]
        )

        or_free = OpenRouterProvider("meta-llama/llama-4:free", settings={})
        or_free.raw_model_name = "raw-llama"
        or_free._apply_reasoning_params({})
        or_free._apply_provider_routing({})
        assert or_free.is_free is True and or_free._get_api_key() in ("fk1", "fk2", "pk-env")
        OpenRouterProvider._model_key_cooldowns[("fk1", or_free.model)] = 9999999999.0
        OpenRouterProvider._model_key_cooldowns[("fk2", "raw-llama")] = 9999999999.0
        OpenRouterProvider._key_cooldowns["pk-env"] = 9999999999.0
        assert or_free._get_api_key() is None
        saved_keys = list(or_free._all_keys)
        or_free._all_keys = []
        or_free.api_key = "solo-k"
        assert or_free._get_api_key() == "solo-k"
        or_free._all_keys = saved_keys
        with monkeypatch.context() as mp:
            mp.setitem(sys.modules, "openai", None)
            assert or_free._get_client_for_key("unpooled-k") is None
            assert or_free._get_client_for_key("") is None

        OpenRouterProvider.reset_cooldowns()
        or_paid = OpenRouterProvider("openai/gpt-4o", settings={})
        assert or_paid.is_free is False and or_paid._get_api_key() == "pk-env"
        or_paid._paid_key = ""
        or_paid.api_key = ""
        assert or_paid._get_api_key() is None
        or_paid._paid_key = "pk-env"
        OpenRouterProvider._key_cooldowns["pk-env"] = 9999999999.0
        assert or_paid._get_api_key() is None
        OpenRouterProvider._key_cooldowns["expired-k"] = 1.0
        OpenRouterProvider._model_key_cooldowns[("expired-k", "m")] = 1.0
        OpenRouterProvider._model_key_cooldowns[("fk1", "m")] = 9999999999.0
        OpenRouterProvider._model_key_cooldowns[("only-mk", "mx")] = 9999999999.0
        assert len(OpenRouterProvider.get_cooldown_status()) >= 2
        assert OpenRouterProvider.reset_cooldowns("absent", "m") == 0
        assert OpenRouterProvider.reset_cooldowns("fk1", "m") == 1
        assert OpenRouterProvider.reset_cooldowns(api_key="pk-env") >= 1
        assert OpenRouterProvider.reset_cooldowns(api_key="only-mk") == 1
        OpenRouterProvider._model_key_cooldowns[("k", "m2")] = 9999999999.0
        assert OpenRouterProvider.reset_cooldowns(model="m2") == 1
        OpenRouterProvider._key_cooldowns["k3"] = 9999999999.0
        assert OpenRouterProvider.reset_cooldowns() >= 1

        with monkeypatch.context() as mp:
            for qval, exp_lvl in (
                (24000, "max"),
                (13000, "xhigh"),
                (7000, "high"),
                (2500, "medium"),
                (500, "low"),
                (0, "none"),
            ):
                mp.setattr(
                    "monika.infrastructure.llm.adaptive_thinking.QuantizedThinkingAllocator.quantize",
                    lambda _b, v=qval: v,
                )
                or_paid.set_thinking_budget(qval)
                assert or_paid.thinking_level == exp_lvl
    finally:
        OpenRouterProvider.reset_cooldowns()
        OpenRouterProvider._client_pool.clear()


@pytest.mark.asyncio
async def test_structured_fallback_and_openrouter_async_and_opencode_full(monkeypatch: pytest.MonkeyPatch) -> None:
    # structured_fallback: regex, parse_structured_output, _extract_raw_text, _find_json_validation_error, _has_client_method
    assert sf.extract_key_values_by_regex("", []) == {}
    reg = sf.extract_key_values_by_regex(
        'a: "hi"\nb: 42\nc: 3.5\nd: true\ne: ["x", "y"]', ["a", "b", "c", "d", "e", "miss"]
    )
    assert reg == {"a": "hi", "b": 42, "c": 3.5, "d": True, "e": ["x", "y"]}

    assert sf.parse_structured_output("", defaults={"a": "x"}).degradation_stage == "failed"
    assert sf.parse_structured_output('{"a": "ok", "b": 2}', pydantic_model=_SampleModel).degradation_stage == "native"
    assert sf.parse_structured_output('{"a": "ok"}', pydantic_model=_SampleModel).degradation_stage == "failed"
    assert sf.parse_structured_output('{"k": 1}').degradation_stage == "native"
    assert sf.parse_structured_output("123").degradation_stage == "failed"
    assert (
        sf.parse_structured_output(
            'prefix ```json\n{"a": "ok", "b": 3}\n```', pydantic_model=_SampleModel
        ).degradation_stage
        == "repaired_json"
    )
    assert (
        sf.parse_structured_output(
            'prefix ```json\n{"a": "bad"}\n```', pydantic_model=_SampleModel, defaults={"a": "def"}
        ).degradation_stage
        == "default_fallback"
    )
    assert sf.parse_structured_output('prefix ```json\n{"k": 1}\n```').degradation_stage == "repaired_json"
    assert (
        sf.parse_structured_output('a: "ok"', pydantic_model=_SampleModel, required_fields=["a", "b"]).degradation_stage
        == "failed"
    )
    assert sf.parse_structured_output('a: "ok"\nb: 1', required_fields=["a", "b"]).success is True
    assert sf.parse_structured_output('a: "ok"', required_fields=["a", "b"], defaults={"b": 9}).data["b"] == 9
    assert sf.parse_structured_output("no fields", defaults={"a": "d"}).degradation_stage == "default_fallback"
    assert sf.parse_structured_output("no fields").degradation_stage == "failed"

    assert sf._extract_raw_text(None) == ""
    assert sf._extract_raw_text(SimpleNamespace(text="t")) == "t"
    assert sf._extract_raw_text(SimpleNamespace(content="c")) == "c"
    assert sf._extract_raw_text({"text": "dt"}) == "dt"
    assert sf._extract_raw_text(123) == "123"

    assert sf._find_json_validation_error("not-dict") is not None
    assert (
        sf._find_json_validation_error({"a": "1"}, required_fields=["", "a", "b"], schema={"required": ["", "c"]})
        is not None
    )
    assert sf._find_json_validation_error({"a": "1", "b": "bad"}, pydantic_model=_SampleModel) is not None
    assert sf._find_json_validation_error({"a": "1", "b": 2}, pydantic_model=_SampleModel) is None

    mm = MagicMock()
    assert sf._has_client_method(mm, "generate") is None
    mm.generate = AsyncMock(return_value='{"a": "1", "b": 2}')
    assert sf._has_client_method(mm, "generate") is not None

    class _ClsMock(MagicMock):
        def generate(self):
            return None

    assert sf._has_client_method(_ClsMock(), "generate") is None
    mm_child = MagicMock()
    mm_child.generate.return_value = "ok"
    assert sf._has_client_method(mm_child, "generate") is not None
    mm_inst = MagicMock()
    mm_inst.generate = lambda *_a, **_kw: "ok"
    assert sf._has_client_method(mm_inst, "generate") is not None

    # invoke_structured_or_freetext & invoke_validated_json_with_repair across all client method shapes
    assert await sf.invoke_structured_or_freetext(SimpleNamespace(), "p", "sys") == {
        "error": "No viable generation method found on client"
    }
    assert (
        await sf.invoke_structured_or_freetext(SimpleNamespace(), "p", "sys", defaults={"a": "d"}, allow_defaults=True)
    )["_is_fallback"] is True

    class _OnlyClassify:
        def __init__(self, seq):
            self._seq = list(seq)

        async def classify_json(self, prompt, system_prompt="", schema=None):
            item = self._seq.pop(0)
            if isinstance(item, Exception):
                raise item
            return item

    assert await sf.invoke_validated_json_with_repair(
        _OnlyClassify([None, {"a": "x", "b": 1}]),
        "p",
        required_fields=["a"],
        extra_kwargs={"x": 1},
        task_role="r",
        max_tokens=100,
    ) == {"a": "x", "b": 1}
    assert await sf.invoke_validated_json_with_repair(
        _OnlyClassify([RuntimeError("fail")]), "p", defaults={"a": "d"}, allow_defaults=True
    ) == {"a": "d", "_is_fallback": True, "_repair_error": "fail"}
    assert "error" in await sf.invoke_validated_json_with_repair(_OnlyClassify([None, None]), "p")

    gc_strict = SimpleNamespace(generate_content=AsyncMock(side_effect=[TypeError("extra"), ""]))
    gc_ok = SimpleNamespace(generate_content=AsyncMock(return_value={"a": "1", "b": 2}))
    assert await sf.invoke_validated_json_with_repair(
        gc_ok, "p", prefer_generate_content=True, extra_kwargs={"foo": 1}, max_tokens=100, task_role="r"
    ) == {"a": "1", "b": 2}
    assert "error" in await sf.invoke_validated_json_with_repair(gc_strict, "p", prefer_generate_content=True)

    async def _gj_sys(prompt, system="", schema=None):
        return '{"a": "1", "b": 2}'

    async def _gj_sp(prompt, system_prompt="", schema=None):
        return 'no json a: "x"\nb: 5'

    async def _gj_pos(*args):
        raise RuntimeError("gj boom")

    assert await sf.invoke_validated_json_with_repair(SimpleNamespace(generate_json=_gj_sys), "p") == {"a": "1", "b": 2}
    assert await sf.invoke_validated_json_with_repair(
        SimpleNamespace(generate_json=_gj_sp), "p", required_fields=["a", "b"]
    ) == {"a": "x", "b": 5}

    class _OpaqueGenJson:
        @property
        def __signature__(self):
            raise ValueError("no sig")

        async def __call__(self, *args):
            raise RuntimeError("gj boom")

    assert "error" in await sf.invoke_validated_json_with_repair(SimpleNamespace(generate_json=_gj_pos), "p")
    assert "error" in await sf.invoke_validated_json_with_repair(SimpleNamespace(generate_json=_OpaqueGenJson()), "p")

    gen_client = SimpleNamespace(generate=AsyncMock(side_effect=["bad", '{"a": "ok", "b": 1}']))
    assert await sf.invoke_validated_json_with_repair(gen_client, "p", system_prompt="s", required_fields=["a"]) == {
        "a": "ok",
        "b": 1,
    }

    # OpenRouterProvider async rotation & wrapper methods
    try:
        OpenRouterProvider.reset_cooldowns()
        OpenRouterProvider._client_pool.clear()
        p_or = OpenRouterProvider("m:free", api_key="fk1", settings={})
        p_or._all_keys = ["fk1", "fk2", "fk3"]

        lim_mock = SimpleNamespace(try_acquire=AsyncMock(side_effect=[False, True, True]))
        monkeypatch.setattr(or_facade, "_openrouter_limiter", lim_mock, raising=False)
        monkeypatch.setattr("monika.infrastructure.providers.openrouter.client._openrouter_limiter", lim_mock)
        monkeypatch.setattr(
            OpenRouterProvider.__mro__[1],
            "generate",
            AsyncMock(side_effect=[RuntimeError("402 insufficient credits"), "or-ok"]),
        )
        assert await p_or.generate("hi") == "or-ok"

        p_paid_or = OpenRouterProvider("openai/gpt-4o", api_key="pk", settings={})
        lim_ok = SimpleNamespace(try_acquire=AsyncMock(return_value=True))
        monkeypatch.setattr(or_facade, "_openrouter_limiter", lim_ok, raising=False)
        monkeypatch.setattr("monika.infrastructure.providers.openrouter.client._openrouter_limiter", lim_ok)
        monkeypatch.setattr(
            OpenRouterProvider.__mro__[1],
            "generate_content",
            AsyncMock(side_effect=RuntimeError("402 insufficient credits")),
        )
        with pytest.raises(APIStatusError) as ei402:
            await p_paid_or.generate_content("s", "u")
        assert ei402.value.status == 402

        monkeypatch.setattr(OpenRouterProvider.__mro__[1], "generate", AsyncMock(side_effect=RuntimeError("503 bad")))
        with pytest.raises(APIStatusError) as ei503:
            await p_paid_or.generate("p")
        assert ei503.value.status == 503

        OpenRouterProvider.reset_cooldowns()
        monkeypatch.setattr(OpenRouterProvider.__mro__[1], "generate", AsyncMock(side_effect=ValueError("unhandled")))
        with pytest.raises(ValueError):
            await p_paid_or.generate("p")

        p_paid_or._get_api_key = lambda: None
        with pytest.raises(APIStatusError, match="All API keys failed or rate-limited"):
            await p_paid_or.run_tool_agent([], [], "sys")
        p_paid_or._get_api_key = lambda: "pk"
        p_paid_or._get_client_for_key = lambda _k: None
        with pytest.raises(APIStatusError):
            await p_paid_or.run_tool_agent([], [], "sys")

        p_paid_or._get_client_for_key = lambda _k: object()
        monkeypatch.setattr(OpenRouterProvider.__mro__[1], "classify_json", AsyncMock(return_value={"ok": 1}))
        assert await p_paid_or.classify_json(
            "", decision_questions=[{"name": "x", "type": "boolean"}], state={"k": 1}
        ) == {"ok": 1}
        assert await p_paid_or.classify_json("p", schema={"type": "object"}) == {"ok": 1}
        assert await p_paid_or.classify_json(
            "p", decision_questions={"x": SimpleNamespace(name="x", instructions="i", type="boolean")}, state={"k": 1}
        ) == {"ok": 1}
        assert await p_paid_or.classify_json(
            "", decision_questions={"x": SimpleNamespace(name="x", instructions="i", type="boolean")}, state=None
        ) == {"ok": 1}

        monkeypatch.setattr(
            OpenRouterProvider.__mro__[1],
            "classify_json",
            AsyncMock(side_effect=RuntimeError("402 insufficient credits")),
        )
        with pytest.raises(APIStatusError):
            await p_paid_or.classify_json("p")

        OpenRouterProvider.reset_cooldowns()
        p_or2 = OpenRouterProvider("m:free", api_key="fk1", settings={})
        p_or2._all_keys = ["fk1", "fk2"]
        monkeypatch.setattr(
            OpenRouterProvider.__mro__[1], "generate", AsyncMock(side_effect=[RuntimeError("429 rate limit"), "ok2"])
        )
        assert await p_or2.generate("hi") == "ok2"
        p_or2._all_keys = ["fk2"]
        OpenRouterProvider.reset_cooldowns()
        with monkeypatch.context() as mp:
            mp.setattr(p_or2, "_handle_rate_limit_error", lambda *_a, **_kw: False)
            monkeypatch.setattr(
                OpenRouterProvider.__mro__[1],
                "generate",
                AsyncMock(side_effect=RuntimeError("402 insufficient credits")),
            )
            with pytest.raises(APIStatusError):
                await p_or2.generate("hi")
            monkeypatch.setattr(
                OpenRouterProvider.__mro__[1], "generate", AsyncMock(side_effect=RuntimeError("429 rate limit"))
            )
            with pytest.raises(RateLimitError):
                await p_or2.generate("hi")
        p_or2._all_keys = ["fk2"]
        OpenRouterProvider.reset_cooldowns()
        monkeypatch.setattr(OpenRouterProvider.__mro__[1], "generate", AsyncMock(side_effect=RuntimeError("429 limit")))
        with pytest.raises(RateLimitError):
            await p_or2.generate("hi")

        monkeypatch.setattr(OpenRouterProvider.__mro__[1], "run_tool_agent", AsyncMock(return_value="ta-ok"))
        assert await p_paid_or.run_tool_agent([], [], "sys") == "ta-ok"
    finally:
        OpenRouterProvider.reset_cooldowns()
        OpenRouterProvider._client_pool.clear()

    # OpenCode: client, wire_formatters, openai_transports, alt_transports
    # _close_task_done_cb
    t_ok = asyncio.create_task(asyncio.sleep(0))
    await t_ok
    _close_task_done_cb(t_ok)
    t_can = asyncio.create_task(asyncio.sleep(10))
    t_can.cancel()
    with pytest.raises(asyncio.CancelledError):
        await t_can
    _close_task_done_cb(t_can)

    async def _fail_coro() -> None:
        raise RuntimeError("close task fail")

    t_err = asyncio.create_task(_fail_coro())
    try:
        await t_err
    except RuntimeError:
        pass
    _close_task_done_cb(t_err)

    monkeypatch.delenv("OPENCODE_API_KEY", raising=False)
    monkeypatch.setattr("monika.infrastructure.providers.opencode.client.vault.get_secret", lambda _k: "")
    oc_no_k = OpenCodeProvider("gpt-5.6-luna", settings={})
    assert oc_no_k.api_key is None and oc_no_k._get_openai_client() is None and oc_no_k._get_anthropic_client() is None
    with pytest.raises(APIStatusError):
        await oc_no_k._dispatch_chat_completions(messages=[])
    with pytest.raises(APIStatusError):
        await oc_no_k._dispatch_messages(messages=[])
    with pytest.raises(APIStatusError):
        await oc_no_k._dispatch_responses(messages=[])
    with pytest.raises(APIStatusError):
        await oc_no_k._dispatch_generate_content(messages=[])

    oc = OpenCodeProvider("oc:deepseek-v4.1-flash", api_key="oc-key", settings={})
    assert (
        oc.provider == "opencode"
        and oc._effective_max_tokens(1000) == 1000
        and oc._effective_max_tokens(None) == oc.max_tokens
    )
    oc._active_watchdog = SimpleNamespace(advance_generation=lambda _n: (_ for _ in ()).throw(RuntimeError("wd")))
    oc._touch_watchdog()
    assert oc._get_openai_client() is not None and oc._get_anthropic_client() is not None
    oc.client = SimpleNamespace(close=AsyncMock(side_effect=RuntimeError("c1")))
    oc._anthropic_client = SimpleNamespace(close=AsyncMock(side_effect=RuntimeError("c2")))
    await oc.aclose()
    await oc.aclose()
    oc.client = SimpleNamespace(close=AsyncMock())
    oc.set_api_key("oc-key-2")
    await asyncio.sleep(0)

    # Wire formatters
    assert oc._parse_json_dict({"a": 1}) == {"a": 1}
    assert oc._parse_json_dict('{"b": 2}') == {"b": 2}
    assert oc._parse_json_dict("[1]") == {}
    assert oc._parse_json_dict("{bad") == {}
    assert oc._parse_json_dict(42) == {}
    assert isinstance(oc._format_anthropic_system_payload(("st", "dy")), list)
    assert isinstance(oc._format_anthropic_system_payload(("", "dy")), list)
    assert isinstance(oc._format_anthropic_system_payload([{"type": "text", "text": "x"}]), list)
    assert oc._format_anthropic_system_payload("") is None

    w_msgs = [
        "raw-str",
        {"role": "system", "content": "sys"},
        {
            "role": "assistant",
            "content": "plain-tc",
            "tool_calls": [{"id": "c0", "function": {"name": "f0", "arguments": "{}"}}],
        },
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [{"id": "c0b", "function": {"name": "f0b", "arguments": "{}"}}],
        },
        {
            "role": "assistant",
            "content": ["plain", {"type": "text", "text": ""}, {"type": "text", "text": "call"}],
            "tool_calls": [{"function": {"name": "f1", "arguments": '{"k":1}'}}],
        },
        {"role": "tool", "tool_call_id": "c0", "content": "res0"},
        {"role": "tool", "tool_call_id": "c1", "content": "res1"},
        {"role": "assistant", "content": [{"type": "thinking", "thinking": "unsig-only"}]},
        {
            "role": "assistant",
            "content": [
                "plain",
                {"type": "thinking", "thinking": ""},
                {"type": "thinking", "thinking": "t"},
                {"type": "text", "text": ""},
                {"type": "text", "text": "ok"},
                {"type": "tool_use", "id": "u1", "name": "f2", "input": {"x": 2}},
                {"type": "tool_result", "tool_use_id": "u1", "content": [{"text": "tr"}]},
            ],
        },
        {"role": "user", "content": [{"type": "text", "text": "only-txt"}]},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "u2", "content": "str-tr"}]},
        {"role": "user", "content": [{"type": "unknown_block"}]},
        {
            "role": "assistant",
            "content": [{"type": "thinking", "thinking": ""}, {"type": "text", "text": ""}, {"type": "unknown_block"}],
        },
        {"role": "assistant", "content": [{"type": "tool_use", "name": "f_noid", "input": {}}]},
        {"role": "user", "content": "ask", "reasoning": "drop"},
    ]
    assert len(oc._messages_to_openai_wire(w_msgs, "sys")) >= 5
    assert len(oc._messages_to_anthropic_wire(w_msgs)) >= 4
    assert len(oc._messages_to_gemini_wire(w_msgs)) >= 4
    assert oc._messages_to_gemini_wire([{"role": "assistant", "tool_calls": ["bad-tc"]}]) == []

    # _close_stream_handle variants (None, sync closer, failing closer)
    await oc_oai._close_stream_handle(SimpleNamespace())
    await oc_oai._close_stream_handle(SimpleNamespace(close=lambda: None))
    await oc_oai._close_stream_handle(SimpleNamespace(close=lambda: (_ for _ in ()).throw(RuntimeError("close fail"))))

    # dispatch_chat_completions
    class _FakeStream:
        def __init__(self, items):
            self._it = list(items)
            self.response = SimpleNamespace(aclose=AsyncMock())

        def __aiter__(self):
            return self

        async def __anext__(self):
            if not self._it:
                raise StopAsyncIteration
            return self._it.pop(0)

    c_ch1 = SimpleNamespace(
        usage=SimpleNamespace(
            prompt_tokens=3,
            completion_tokens=2,
            prompt_tokens_details=SimpleNamespace(cached_tokens=1),
            cost=0.01,
            billing_source="balance",
        ),
        choices=[
            SimpleNamespace(
                finish_reason=None,
                delta=SimpleNamespace(
                    content="hi",
                    reasoning_content="th",
                    tool_calls=[
                        SimpleNamespace(index=0, id="tc1", function=SimpleNamespace(name="f1", arguments='{"a":'))
                    ],
                ),
            )
        ],
    )
    c_ch2 = SimpleNamespace(
        choices=[
            SimpleNamespace(
                finish_reason="stop",
                delta=SimpleNamespace(
                    content=None,
                    reasoning_content=None,
                    reasoning="r2",
                    tool_calls=[SimpleNamespace(index=0, id=None, function=SimpleNamespace(name="", arguments="1}"))],
                ),
            )
        ]
    )
    oc._save_token_usage = AsyncMock()
    oc.client = SimpleNamespace(
        chat=SimpleNamespace(
            completions=SimpleNamespace(
                create=AsyncMock(return_value=_FakeStream([SimpleNamespace(choices=None), c_ch1, c_ch2]))
            )
        )
    )
    deltas_oc: list[str] = []
    r_cc = await oc._generate_raw(
        messages=[{"role": "user", "content": "hi"}],
        tools=[{"name": "f1", "description": "d", "parameters": {"type": "object"}}],
        tool_choice="auto",
        response_format={"type": "json_object"},
        temperature=0.2,
        thinking_level="high",
        on_delta=deltas_oc.append,
    )
    assert r_cc.stop_reason == "tool_use" and deltas_oc == ["hi"]

    oc_toggle = OpenCodeProvider("longcat-2.0", api_key="k", thinking_level="high", settings={})
    oc_toggle._save_token_usage = AsyncMock()
    oc_toggle.default_temperature = None
    c_extra_chunks = [
        SimpleNamespace(
            usage=SimpleNamespace(
                prompt_tokens=1,
                completion_tokens=1,
                prompt_tokens_details=None,
                model_extra={"cost": 0.02, "billing_source": ""},
            ),
            model_extra={"cost": 0.02},
            choices=[SimpleNamespace(finish_reason=None, delta=None)],
        ),
        SimpleNamespace(
            choices=[
                SimpleNamespace(
                    finish_reason="stop",
                    delta=SimpleNamespace(
                        content="x",
                        reasoning_content="",
                        reasoning="",
                        tool_calls=[
                            SimpleNamespace(index=0, id=None, function=None),
                            SimpleNamespace(index=0, id=None, function=SimpleNamespace(name="f2", arguments="")),
                            SimpleNamespace(index=0, id=None, function=SimpleNamespace(name="", arguments="{bad_json")),
                        ],
                    ),
                )
            ]
        ),
    ]
    oc_toggle.client = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=AsyncMock(return_value=_FakeStream(c_extra_chunks))))
    )
    oc_toggle.model_spec = oc_models.OpenCodeModelSpec(
        dialect="chat-completions", supported_tool_choices=(), reasoning_style="toggle"
    )
    await oc_toggle._dispatch_chat_completions(
        messages=[{"role": "user", "content": "hi"}],
        tools=[{"name": "f1", "description": "d", "parameters": {"type": "object"}}],
    )
    oc_toggle.client = SimpleNamespace(
        chat=SimpleNamespace(
            completions=SimpleNamespace(
                create=AsyncMock(
                    return_value=_FakeStream(
                        [
                            SimpleNamespace(
                                choices=[
                                    SimpleNamespace(
                                        finish_reason="length",
                                        delta=SimpleNamespace(
                                            content=None,
                                            reasoning_content=None,
                                            reasoning=None,
                                            tool_calls=[
                                                SimpleNamespace(
                                                    index=0, id="x", function=SimpleNamespace(name="f", arguments="{}")
                                                )
                                            ],
                                        ),
                                    )
                                ]
                            )
                        ]
                    )
                )
            )
        )
    )
    await oc_toggle._dispatch_chat_completions(messages=[{"role": "user", "content": "hi"}])

    # dispatch_chat_completions timeouts
    wait_seq = iter([False, True])

    async def _to_wait(coro, **_kw):
        if next(wait_seq, True):
            coro.close()
            raise asyncio.TimeoutError
        return await coro

    with monkeypatch.context() as mp:
        oc.client = SimpleNamespace(
            chat=SimpleNamespace(completions=SimpleNamespace(create=AsyncMock(return_value=_FakeStream([c_ch1]))))
        )
        mp.setattr("monika.infrastructure.providers.opencode.openai_transports.asyncio.wait_for", _to_wait)
        with pytest.raises(StreamTimeoutError):
            await oc._dispatch_chat_completions(messages=[{"role": "user", "content": "hi"}])

    mono_seq = iter([0.0, 10000.0, 10000.0])
    with monkeypatch.context() as mp:
        oc.client = SimpleNamespace(
            chat=SimpleNamespace(completions=SimpleNamespace(create=AsyncMock(return_value=_FakeStream([c_ch1]))))
        )
        mp.setattr(
            "monika.infrastructure.providers.opencode.openai_transports.time.monotonic", lambda: next(mono_seq, 10000.0)
        )
        with pytest.raises(StreamSafetyTimeoutError):
            await oc._dispatch_chat_completions(messages=[{"role": "user", "content": "hi"}])

    # dispatch_responses
    oc_resp = OpenCodeProvider("gpt-5.6-luna", api_key="k", settings={})
    oc_resp._save_token_usage = AsyncMock()
    monkeypatch.setattr(
        "monika.infrastructure.providers.opencode.openai_transports.execute_responses_request",
        AsyncMock(
            return_value=(
                StreamResult(text='{"k": 1}', usage={"input_tokens": 1, "output_tokens": 2}),
                {"completed": True, "stop_reason": "end_turn"},
            )
        ),
    )
    assert await oc_resp.generate("hi") == '{"k": 1}'

    # dispatch_messages (incl. non-reasoning temp/default_temp, timeout/safety, non-delta/thinking blocks, empty usage)
    ev0 = SimpleNamespace(type="ping", delta=None)
    ev1 = SimpleNamespace(type="content_block_delta", delta=SimpleNamespace(type="thinking_delta", thinking="th"))
    ev1b = SimpleNamespace(type="content_block_delta", delta=SimpleNamespace(type="thinking_delta", thinking=""))
    ev2 = SimpleNamespace(type="content_block_delta", delta=SimpleNamespace(type="text_delta", text="hi"))
    ev3 = SimpleNamespace(type="content_block_delta", delta=SimpleNamespace(type="input_json_delta", text=""))
    final_msg = SimpleNamespace(
        stop_reason="end_turn",
        content=[
            SimpleNamespace(type="thinking", thinking="thk_blk", signature="s"),
            SimpleNamespace(type="text", text="hi"),
            SimpleNamespace(type="unknown_blk"),
            SimpleNamespace(type="tool_use", id="t1", name="fn", input={"a": 1}),
        ],
        usage=SimpleNamespace(
            input_tokens=2, output_tokens=3, cache_read_input_tokens=1, cost=0.01, billing_source="balance"
        ),
    )

    class _FakeAnthropicStream:
        def __init__(self, events, fmsg):
            self._ev = list(events)
            self._fmsg = fmsg

        def __aiter__(self):
            return self

        async def __anext__(self):
            if not self._ev:
                raise StopAsyncIteration
            return self._ev.pop(0)

        async def get_final_message(self):
            return self._fmsg

    @asynccontextmanager
    async def _anth_ctx(**_kw):
        yield _FakeAnthropicStream([ev0, ev1, ev1b, ev2, ev3], final_msg)

    oc_anth = OpenCodeProvider("claude-haiku-5-5", api_key="k", thinking_level="high", settings={})
    oc_anth._save_token_usage = AsyncMock()
    oc_anth._anthropic_client = SimpleNamespace(messages=SimpleNamespace(stream=_anth_ctx))
    deltas_a: list[str] = []
    r_anth = await oc_anth.run_tool_agent(
        [{"role": "user", "content": "hi"}],
        [{"name": "fn", "description": "d", "parameters": {"type": "object"}}],
        "sys",
        tool_choice="required",
        on_delta=deltas_a.append,
    )
    assert deltas_a == ["hi"] and any(b.type == "thinking" for b in r_anth.content)

    # Non-reasoning Anthropic branches: temperature/default_temperature, tool_choice=auto/dict, empty thinking/usage
    final_msg_min = SimpleNamespace(
        stop_reason="end_turn", content=[SimpleNamespace(type="thinking", thinking="")], usage=None
    )

    @asynccontextmanager
    async def _anth_ctx_min(**_kw):
        yield _FakeAnthropicStream([ev1, ev2], final_msg_min)

    oc_anth_min = OpenCodeProvider("claude-haiku-5-5", api_key="k", thinking_level="none", settings={})
    oc_anth_min._save_token_usage = AsyncMock()
    oc_anth_min.model_spec = oc_models.OpenCodeModelSpec(
        dialect="messages",
        supports_reasoning=False,
        supports_temperature=True,
        supported_tool_choices=("auto", "none", "required", "tool"),
    )
    oc_anth_min._anthropic_client = SimpleNamespace(messages=SimpleNamespace(stream=_anth_ctx_min))
    await oc_anth_min.run_tool_agent(
        [{"role": "user", "content": "hi"}],
        [{"name": "fn", "description": "d", "parameters": {"type": "object"}}],
        "",
        temperature=0.3,
        tool_choice="auto",
    )
    oc_anth_min.default_temperature = 0.2
    await oc_anth_min.run_tool_agent(
        [{"role": "user", "content": "hi"}],
        [{"name": "fn", "description": "d", "parameters": {"type": "object"}}],
        "",
        tool_choice={"type": "tool", "name": "fn"},
    )
    oc_anth_min.default_temperature = None
    oc_anth_min.model_spec = oc_models.OpenCodeModelSpec(
        dialect="messages", supports_reasoning=False, supports_temperature=True, supported_tool_choices=()
    )
    await oc_anth_min.run_tool_agent(
        [{"role": "user", "content": "hi"}],
        [{"name": "fn", "description": "d", "parameters": {"type": "object"}}],
        "",
        tool_choice="auto",
    )

    # Anthropic stream TimeoutError & StreamSafetyTimeoutError
    @asynccontextmanager
    async def _anth_ctx_ev(**_kw):
        yield _FakeAnthropicStream([ev2], final_msg_min)

    oc_anth_min._anthropic_client = SimpleNamespace(messages=SimpleNamespace(stream=_anth_ctx_ev))
    with monkeypatch.context() as mp:

        async def _to_anth(coro, **_kw):
            coro.close()
            raise asyncio.TimeoutError

        mp.setattr("monika.infrastructure.providers.opencode.alt_transports.asyncio.wait_for", _to_anth)
        with pytest.raises(StreamTimeoutError):
            await oc_anth_min._dispatch_messages(messages=[{"role": "user", "content": "hi"}])

    mono_anth = iter([0.0, 10000.0, 10000.0])
    with monkeypatch.context() as mp:
        mp.setattr(
            "monika.infrastructure.providers.opencode.alt_transports.time.monotonic", lambda: next(mono_anth, 10000.0)
        )
        with pytest.raises(StreamSafetyTimeoutError):
            await oc_anth_min._dispatch_messages(messages=[{"role": "user", "content": "hi"}])

    # dispatch_generate_content
    oc_gem = OpenCodeProvider("gemini-4-argon", api_key="k", thinking_level="high", settings={})
    oc_gem._save_token_usage = AsyncMock()

    async def _gem_stream(url, payload, headers, parser, config, model_name, touch_callback=None):
        sr_g = StreamResult()
        parser({"promptFeedback": {"blockReason": "SAFETY"}}, sr_g)
        return sr_g

    monkeypatch.setattr("monika.infrastructure.providers.opencode.alt_transports.streaming_request", _gem_stream)
    with pytest.raises(APIStatusError, match="blocked"):
        await oc_gem._generate_raw(
            messages=[{"role": "user", "content": "hi"}],
            response_format={"json_schema": {"schema": {"type": "object"}}},
        )

    async def _gem_stream_ok(url, payload, headers, parser, config, model_name, touch_callback=None):
        sr_g = StreamResult()
        parser(
            {
                "candidates": [
                    {
                        "content": {"parts": [{"text": '{"k": 1}'}, {"functionCall": {"name": "f1", "args": {}}}]},
                        "finishReason": "STOP",
                    }
                ],
                "usageMetadata": {"promptTokenCount": 1, "candidatesTokenCount": 2},
            },
            sr_g,
        )
        return sr_g

    monkeypatch.setattr("monika.infrastructure.providers.opencode.alt_transports.streaming_request", _gem_stream_ok)
    deltas_g: list[str] = []
    res_g = await oc_gem._generate_raw(
        messages=[{"role": "user", "content": "hi"}],
        system_prompt="sys",
        tools=[{"name": "f1", "description": "d", "parameters": {"type": "object"}}],
        tool_choice="auto",
        on_delta=deltas_g.append,
    )
    assert res_g.stop_reason == "tool_use" and deltas_g == ['{"k": 1}']

    async def _gem_stream_empty(url, payload, headers, parser, config, model_name, touch_callback=None):
        return StreamResult(text="", tool_calls=[], usage={})

    monkeypatch.setattr("monika.infrastructure.providers.opencode.alt_transports.streaming_request", _gem_stream_empty)
    oc_gem.default_temperature = None
    oc_gem.model_spec = oc_models.OpenCodeModelSpec(
        dialect="generate-content", supports_temperature=True, supported_tool_choices=(), reasoning_efforts=()
    )
    res_g_empty = await oc_gem._generate_raw(
        messages=[{"role": "user", "content": "hi"}],
        temperature=0.4,
        tools=[{"name": "f1", "description": "d", "parameters": {"type": "object"}}],
        tool_choice="none",
        response_format={"json_schema": {"schema": "not-dict"}},
    )
    assert res_g_empty.content == []
    oc_gem.default_temperature = 0.1
    await oc_gem._generate_raw(messages=[{"role": "user", "content": "hi"}])
    oc_gem.default_temperature = None
    await oc_gem._generate_raw(messages=[{"role": "user", "content": "hi"}])

    # _generate_structured (immediate valid JSON, 500 re-raise, 400 fallback + repair, no-structured-output)
    oc._generate_raw = AsyncMock(return_value=MockResponse(content=[MockBlock(type="text", text='{"ok": 1}')]))
    assert await oc.classify_json("p", schema={"type": "object", "properties": {"ok": {"type": "integer"}}}) == {
        "ok": 1
    }

    oc._generate_raw = AsyncMock(side_effect=APIStatusError(status=500, message="boom"))
    with pytest.raises(APIStatusError):
        await oc.classify_json("p", schema={"type": "object"})

    oc._generate_raw = AsyncMock(
        side_effect=[
            APIStatusError(status=400, message="bad schema"),
            MockResponse(content=[MockBlock(type="text", text="not json")]),
            MockResponse(content=[MockBlock(type="text", text='{"ok": 1}')]),
        ]
    )
    assert await oc.classify_json("p", schema={"type": "object", "properties": {"ok": {"type": "integer"}}}) == {
        "ok": 1
    }

    oc._generate_raw = AsyncMock(return_value=MockResponse(content=[]))
    oc.model_spec = oc_models.OpenCodeModelSpec(dialect="chat-completions", supports_structured_output=False)
    assert await oc.classify_json("p", schema={"type": "object"}) == {}
    assert await oc.classify_json("p", schema=None) is None
