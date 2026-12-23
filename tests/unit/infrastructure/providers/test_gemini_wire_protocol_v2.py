"""Unit tests for Gemini 3.x/4.x, Gemma 4, and Decision-2 wire-protocol contracts."""

from __future__ import annotations

import pytest

from monika.infrastructure.providers.gemini import request_builder as rb
from monika.infrastructure.providers.gemini.client import GeminiProvider
from monika.infrastructure.providers.gemini.decision_provider import _is_valid_multimodal_blocks


def _make_provider(model: str, *, thinking_level: str = "medium", max_tokens: int = 2048) -> GeminiProvider:
    p = GeminiProvider(
        model,
        free_api_keys=["fk1"],
        thinking_level=thinking_level,
        max_tokens=max_tokens,
        settings={},
    )
    p.resolved_model = model
    return p


def test_gemma4_wire_protocol_omits_thinking_sampling_and_schema_while_enforcing_headroom() -> None:
    GeminiProvider.clear_cooldowns()
    try:
        p = _make_provider("gemma-4-26b-a4b-it", thinking_level="medium", max_tokens=1024)
        assert rb.is_gemma_model(p.model) is True
        assert rb.should_omit_sampling_params(p.model) is True
        assert rb.build_thinking_config(p) is None

        # Single object schema -> prompted JSON, no responseSchema, min 8192 tokens
        obj_schema = {"type": "OBJECT", "properties": {"decision": {"type": "STRING"}}}
        pl_obj, cap_obj = rb.build_generate_payload(p, "Audit setup", "sys", 0.0, 1024, obj_schema)
        assert cap_obj >= 8192
        assert "temperature" not in pl_obj["generationConfig"]
        assert "thinkingConfig" not in pl_obj["generationConfig"]
        assert "responseSchema" not in pl_obj["generationConfig"]
        assert "responseMimeType" not in pl_obj["generationConfig"]
        assert "<json_output_format>" in pl_obj["contents"][0]["parts"][0]["text"]

        # Root ARRAY schema -> min 16384 tokens
        arr_schema = {"type": "ARRAY", "items": {"type": "OBJECT", "properties": {"id": {"type": "INTEGER"}}}}
        pl_arr, cap_arr = rb.build_generate_payload(p, "Classify 10", "sys", None, 2048, arr_schema)
        assert cap_arr >= 16384
        assert "responseSchema" not in pl_arr["generationConfig"]

        # Object wrapping `items: ARRAY` -> min 16384 tokens
        wrap_schema = {"type": "OBJECT", "properties": {"items": arr_schema}}
        _, cap_wrap = rb.build_generate_payload(p, "Classify 10", "sys", None, 2048, wrap_schema)
        assert cap_wrap >= 16384

        # Non-dict schema helper edge
        assert rb._is_batch_array_schema(None) is False
        assert rb._is_batch_array_schema({"type": "OBJECT"}) is False
        assert rb._is_batch_array_schema({"type": "OBJECT", "properties": {"items": {"type": "STRING"}}}) is False

        # Image-only generate payload with empty prompt (covers user_parts non-empty & actual_prompt empty)
        pl_img_only, _ = rb.build_generate_payload(
            p, "", "", None, 1024, None, blocks=[{"type": "image", "data": "abc", "mime_type": "image/png"}]
        )
        assert len(pl_img_only["contents"][0]["parts"]) == 1
        assert "inlineData" in pl_img_only["contents"][0]["parts"][0]

        # Tool agent payload on Gemma 4 -> min 8192, no temperature, no thinkingConfig
        pl_tool, cap_tool = rb.build_tool_agent_payload(
            p, [{"role": "user", "content": "hi"}], [], "sys", None, {"max_tokens": 1024, "temperature": 0.0}
        )
        assert cap_tool >= 8192
        assert "temperature" not in pl_tool["generationConfig"]
        assert "thinkingConfig" not in pl_tool["generationConfig"]
    finally:
        GeminiProvider.clear_cooldowns()


def test_gemini3_and_legacy25_sampling_and_trailing_model_guard() -> None:
    GeminiProvider.clear_cooldowns()
    try:
        p35 = _make_provider("gemini-3.5-flash-lite", thinking_level="medium", max_tokens=4096)
        assert rb.is_gemma_model(p35.model) is False
        assert rb.should_omit_sampling_params(p35.model) is True
        pl35, _ = rb.build_generate_payload(
            p35, "hi", "sys", 0.0, 4096, {"type": "OBJECT", "properties": {"ok": {"type": "BOOLEAN"}}}
        )
        assert "temperature" not in pl35["generationConfig"]
        assert "responseSchema" in pl35["generationConfig"]
        assert pl35["generationConfig"]["thinkingConfig"] == {"thinkingLevel": "MEDIUM"}
        assert rb.build_thinking_config(p35, thinking_level_override="custom_fallback") == {"thinkingLevel": "MEDIUM"}

        p25 = _make_provider("gemini-2.5-flash", thinking_level="none", max_tokens=2048)
        assert rb.should_omit_sampling_params(p25.model) is False
        pl25, _ = rb.build_generate_payload(p25, "hi", "sys", 0.2, 2048, None)
        assert pl25["generationConfig"]["temperature"] == 0.2

        # Trailing model turn without dynamic note -> appends user Continue.
        c_no_dyn = rb.messages_to_gemini_contents([{"role": "assistant", "content": "prior"}], "")
        assert c_no_dyn[-1] == {"role": "user", "parts": [{"text": "Continue."}]}

        # Trailing model turn with dynamic note -> appends user dynamic_note
        c_with_dyn = rb.messages_to_gemini_contents([{"role": "assistant", "content": "prior"}], "dyn-tail")
        assert c_with_dyn[-1] == {"role": "user", "parts": [{"text": "dyn-tail"}]}
    finally:
        GeminiProvider.clear_cooldowns()


def test_decision_provider_allows_ultra_high_for_images_only() -> None:
    assert (
        _is_valid_multimodal_blocks(
            [{"type": "image", "data": "abc", "mime_type": "image/png", "resolution": "ultra_high"}]
        )
        is True
    )
    assert (
        _is_valid_multimodal_blocks(
            [{"type": "video", "data": "abc", "mime_type": "video/mp4", "resolution": "medium"}]
        )
        is True
    )
    with pytest.raises(ValueError, match="Unsupported image resolution"):
        _is_valid_multimodal_blocks([{"type": "image", "data": "abc", "resolution": "mega"}])
    with pytest.raises(ValueError, match="ultra_high is image-only"):
        _is_valid_multimodal_blocks([{"type": "video", "data": "abc", "resolution": "ultra_high"}])
    with pytest.raises(ValueError, match="ultra_high is image-only"):
        _is_valid_multimodal_blocks([{"type": "pdf", "data": "abc", "resolution": "ultra_high"}])
