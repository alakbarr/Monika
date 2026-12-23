# ==============================================================================
# File: tests/provider/test_provider_protocols.py
# Description: Tests for OpenAI protocol schema/text helpers, Gemini SSE stream
# parser/safety/schema sanitizer, and RuntimeModelRegistry hot-swapping.
# ==============================================================================

from __future__ import annotations

import threading
from types import SimpleNamespace

from monika.core.models.store import ModelCatalogStore
from monika.infrastructure.llm.rate_limiting.streaming import StreamResult
from monika.infrastructure.providers.base_provider import resolve_catalog_wire_model
from monika.infrastructure.providers.gemini_protocol import (
    GEMINI_THINKING_LEVEL_MAP,
    _check_gemini_block,
    _gemini_stream_parser,
    _sanitize_schema_for_gemini,
)
from monika.infrastructure.providers.openai_protocol import (
    _canonicalize_schema,
    _extract_message_text,
    make_openai_strict_schema,
    sanitize_tool_parameters_schema,
)


# ---------------------------------------------------------------------------
# OpenAI protocol helpers
# ---------------------------------------------------------------------------


def test_openai_extract_message_text_fallbacks():
    assert _extract_message_text(None) == ""
    assert (
        _extract_message_text(SimpleNamespace(message=SimpleNamespace(content="  <think>hidden</think>Final answer  ")))
        == "Final answer"
    )
    assert (
        _extract_message_text(SimpleNamespace(message=SimpleNamespace(content=None, reasoning="Reasoned text")))
        == "Reasoned text"
    )
    assert (
        _extract_message_text(
            SimpleNamespace(
                message=SimpleNamespace(
                    content=None,
                    reasoning=None,
                    reasoning_content=None,
                    model_extra={"thought": "Extra thought"},
                )
            )
        )
        == "Extra thought"
    )

    class _DumpMsg:
        content = None
        reasoning = None
        reasoning_content = None
        model_extra = {}

        def model_dump(self) -> dict[str, str]:
            return {"content": "From model_dump"}

    assert _extract_message_text(SimpleNamespace(message=_DumpMsg())) == "From model_dump"


def test_openai_schema_canonicalize_sanitize_and_strict():
    a = {"b": 1, "a": [{"z": 2, "y": 3}]}
    b = {"a": [{"y": 3, "z": 2}], "b": 1}
    assert list(_canonicalize_schema(a).keys()) == ["a", "b"]
    assert _canonicalize_schema(a) == _canonicalize_schema(b)

    dirty = {
        "type": "object",
        "properties": {
            "symbol": {"type": ["string", "null"], "default": None},
            "tags": {"type": "array"},
            "limit": {"anyOf": [{"type": "integer"}, {"type": "null"}]},
            "meta": {"type": "object"},
        },
        "required": ["symbol"],
    }
    cleaned = sanitize_tool_parameters_schema(dirty)
    assert "default" not in cleaned["properties"]["symbol"]
    assert cleaned["properties"]["symbol"]["type"] == "string"
    assert cleaned["properties"]["tags"]["items"] == {"type": "string"}
    assert cleaned["properties"]["limit"]["type"] == "integer"
    assert "anyOf" not in cleaned["properties"]["limit"]
    assert cleaned["properties"]["meta"]["properties"] == {}

    strict = make_openai_strict_schema(cleaned)
    assert strict["additionalProperties"] is False
    assert set(strict["required"]) == {"symbol", "tags", "limit", "meta"}
    # Optional fields became nullable via anyOf
    assert {"type": "null"} in strict["properties"]["limit"]["anyOf"]
    assert {"type": "null"} in strict["properties"]["tags"]["anyOf"]
    assert strict["properties"]["meta"]["additionalProperties"] is False


# ---------------------------------------------------------------------------
# Gemini protocol helpers
# ---------------------------------------------------------------------------


def test_gemini_stream_parser_and_safety_blocks():
    result = StreamResult()
    done1 = _gemini_stream_parser(
        {
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {"thought": True, "text": "Step 1.", "thoughtSignature": "sig-abc"},
                            {"text": "Buy bias rejected."},
                            {
                                "functionCall": {"name": "get_atr", "args": {"symbol": "XAUUSD"}},
                                "thoughtSignature": "sig-fn",
                            },
                        ]
                    }
                }
            ]
        },
        result,
    )
    assert done1 is False
    assert result.thinking_text == "Step 1."
    assert getattr(result, "thought_signature") == "sig-abc"
    assert result.text == "Buy bias rejected."
    assert result.tool_calls == [{"name": "get_atr", "args": {"symbol": "XAUUSD"}, "thoughtSignature": "sig-fn"}]

    done2 = _gemini_stream_parser(
        {
            "candidates": [{"finishReason": "STOP", "content": {"parts": []}}],
            "usageMetadata": {"promptTokenCount": 100, "candidatesTokenCount": 25},
        },
        result,
    )
    assert done2 is True
    assert result.finish_reason == "STOP"
    assert result.usage["promptTokenCount"] == 100

    assert _check_gemini_block("not-a-dict") == "invalid_response_format"
    assert (
        _check_gemini_block({"promptFeedback": {"blockReason": "PROHIBITED_CONTENT"}})
        == "prompt_blocked:PROHIBITED_CONTENT"
    )
    assert _check_gemini_block({"candidates": []}) == "empty_candidates"
    assert _check_gemini_block({"candidates": [{"finishReason": "SAFETY"}]}) == "candidate_blocked:SAFETY"
    assert _check_gemini_block({"candidates": [{"finishReason": "STOP"}]}) is None
    assert GEMINI_THINKING_LEVEL_MAP["xhigh"] == "HIGH"
    assert resolve_catalog_wire_model("gemini", "gemini-4") == "gemini-4-carbon"


def test_gemini_sanitize_schema_handles_refs_allof_nullable_and_enums():
    raw = {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$defs": {"Pair": {"type": "string", "enum": ["EURUSD", "XAUUSD"]}},
        "allOf": [
            {"type": "object", "properties": {"pair": {"$ref": "#/$defs/Pair"}}, "required": ["pair"]},
            {
                "type": "object",
                "properties": {
                    "note": {"anyOf": [{"type": "string"}, {"type": "null"}]},
                    "levels": {"type": "array"},
                },
            },
        ],
        "additionalProperties": False,
    }
    clean = _sanitize_schema_for_gemini(raw)
    assert "$schema" not in clean
    assert "additionalProperties" not in clean
    assert clean["type"] == "OBJECT"
    assert clean["required"] == ["pair"]
    assert clean["properties"]["pair"]["type"] == "STRING"
    assert clean["properties"]["pair"]["enum"] == ["EURUSD", "XAUUSD"]
    assert clean["properties"]["note"]["type"] == "STRING"
    assert clean["properties"]["note"]["nullable"] is True
    assert clean["properties"]["levels"]["type"] == "ARRAY"
    assert clean["properties"]["levels"]["items"] == {"type": "STRING"}


# ---------------------------------------------------------------------------
# RuntimeModelRegistry
# ---------------------------------------------------------------------------


def test_runtime_model_registry_threadsafe_overrides():
    reg = ModelCatalogStore.get_instance()
    reg.clear_overrides()
    try:
        assert ModelCatalogStore.get_instance() is reg

        errors: list[Exception] = []

        def _worker(idx: int) -> None:
            try:
                reg.set_role_model(f"role_{idx}", f"model-{idx}", slot="primary")
                reg.set_role_model(f"role_{idx}", f"fallback-{idx}", slot="fallback_1")
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=_worker, args=(i,)) for i in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert not errors
        assert reg.get_role_model("role_2", slot="primary") == "model-2"
        assert reg.get_role_model("role_2", slot="fallback_1") == "fallback-2"

        snapshot = reg.get_all_overrides()
        assert len(snapshot) == 6
        snapshot["role_0"]["primary"] = "mutated"
        assert reg.get_role_model("role_0", slot="primary") == "model-0"

        reg.clear_overrides("role_0")
        assert reg.get_role_model("role_0", slot="primary") is None
        assert reg.get_role_model("role_1", slot="primary") == "model-1"
    finally:
        reg.clear_overrides()
