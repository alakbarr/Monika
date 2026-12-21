# ==============================================================================
# File: infrastructure/providers/gemini_protocol.py
# ==============================================================================

"""
Gemini Protocol, Schema Sanitization, and Response Liveness Checkers.
"""

from __future__ import annotations

import logging
from typing import Any, Optional

from monika.infrastructure.llm.rate_limiting.streaming import StreamResult

logger = logging.getLogger("TradingAgent.GeminiProvider")


def _gemini_stream_parser(chunk: dict, result: StreamResult) -> bool:
    if not isinstance(chunk, dict):
        return False
    candidates = chunk.get("candidates", [])
    if candidates:
        cand = candidates[0]
        content = cand.get("content", {})
        parts = content.get("parts", [])
        for part in parts:
            if part.get("thought") is True:
                result.thinking_text += part.get("text", "")
                ts = part.get("thoughtSignature") or part.get("thought_signature")
                if ts and not getattr(result, "thought_signature", None):
                    setattr(result, "thought_signature", ts)
            elif "text" in part:
                result.text += part.get("text", "")
            elif "functionCall" in part:
                fc = part["functionCall"]
                ts = part.get("thoughtSignature") or part.get("thought_signature") or fc.get("id")
                result.tool_calls.append(
                    {"name": fc.get("name", ""), "args": fc.get("args", {}), "thoughtSignature": ts}
                )
        finish = cand.get("finishReason", "")
        if finish:
            result.finish_reason = finish

    if "usageMetadata" in chunk:
        result.usage = chunk["usageMetadata"]

    return bool(result.finish_reason)


def _sanitize_schema_for_gemini(schema: dict) -> dict:
    if not isinstance(schema, dict):
        return schema

    from monika.infrastructure.providers.schema_normalizer import inline_json_refs

    schema = inline_json_refs(schema)
    if not isinstance(schema, dict):
        return schema

    sanitized = {}
    for k, v in schema.items():
        if k in ("additionalProperties", "$schema"):
            continue
        if k == "allOf" and isinstance(v, list):
            merged_properties = {}
            merged_required = set()
            for item in v:
                if isinstance(item, dict):
                    s_item = _sanitize_schema_for_gemini(item)
                    merged_properties.update(s_item.get("properties", {}))
                    merged_required.update(s_item.get("required", []))
            sanitized["type"] = "OBJECT"
            if merged_properties:
                sanitized["properties"] = merged_properties
            if merged_required:
                sanitized["required"] = sorted(merged_required)
            continue
        if k in ("anyOf", "oneOf") and isinstance(v, list):
            non_null_items = [
                item for item in v if isinstance(item, dict) and str(item.get("type", "")).lower() != "null"
            ]
            has_null = any(isinstance(item, dict) and str(item.get("type", "")).lower() == "null" for item in v)
            if len(non_null_items) == 1:
                inner = _sanitize_schema_for_gemini(non_null_items[0])
                for ik, iv in inner.items():
                    sanitized[ik] = iv
                if has_null:
                    sanitized["nullable"] = True
                continue
            elif len(non_null_items) > 1:
                raw_types = [str(it.get("type", "")).lower() for it in non_null_items]
                if all(t == "integer" for t in raw_types):
                    sanitized["type"] = "INTEGER"
                elif all(t in ("integer", "number") for t in raw_types):
                    sanitized["type"] = "NUMBER"
                else:
                    sanitized["type"] = "STRING"
                types_str = ", ".join(str(it.get("type", "object")) for it in non_null_items)
                sanitized["description"] = (schema.get("description", "") + f" (Accepted types: {types_str})").strip()
                if has_null:
                    sanitized["nullable"] = True
                continue
        if k == "type" and isinstance(v, list):
            valid_types = [t for t in v if t != "null"]
            sanitized[k] = valid_types[0].upper() if valid_types else "STRING"
            if "null" in v:
                sanitized["nullable"] = True
            continue
        if k == "type" and isinstance(v, str):
            if "enum" in schema:
                sanitized[k] = "STRING"
            else:
                sanitized[k] = v.upper()
            continue
        if k == "enum" and isinstance(v, list):
            sanitized[k] = [str(x) for x in v]
            if "type" in sanitized:
                sanitized["type"] = "STRING"
            continue

        if isinstance(v, dict):
            sanitized[k] = _sanitize_schema_for_gemini(v)
        elif isinstance(v, list):
            sanitized[k] = [_sanitize_schema_for_gemini(item) if isinstance(item, dict) else item for item in v]
        else:
            sanitized[k] = v

    if sanitized.get("type") == "ARRAY" and not sanitized.get("items"):
        sanitized["items"] = {"type": "STRING"}

    return sanitized


GEMINI_THINKING_LEVEL_MAP = {
    "none": "MINIMAL",
    "minimal": "MINIMAL",
    "low": "LOW",
    "medium": "MEDIUM",
    "high": "HIGH",
    "xhigh": "HIGH",
    "max": "HIGH",
}


def supports_gemini_xhigh_thinking(model_name: str) -> bool:
    """Return True when the Gemini model supports XHIGH thinking (via UDMC catalog or known frontier tier)."""
    from monika.infrastructure.providers.base_provider import resolve_catalog_model_spec

    cleaned = str(model_name or "").strip()
    if cleaned:
        spec = resolve_catalog_model_spec(cleaned, provider_hint="gemini")
        if spec is not None and spec.reasoning.supported_efforts:
            return "xhigh" in spec.reasoning.supported_efforts
    lower = cleaned.lower()
    return "gemini-4-hydrogen" in lower or "gemini-4-neon" in lower or "helium" in lower


def resolve_gemini_thinking_level(model_name: str, thinking_level: Optional[str]) -> str:
    """Resolve vendor Gemini API thinkingLevel respecting model-specific XHIGH vs HIGH caps."""
    lvl = str(thinking_level or "none").strip().lower()
    if lvl in ("xhigh", "extended", "max"):
        return "XHIGH" if supports_gemini_xhigh_thinking(model_name) else "HIGH"
    return GEMINI_THINKING_LEVEL_MAP.get(lvl, "MINIMAL")


def _check_gemini_block(data: Any) -> Optional[str]:
    """Return block reason if response was blocked or empty, None if OK."""
    if not isinstance(data, dict):
        return "invalid_response_format"

    pf = data.get("promptFeedback", {})
    block_reason = pf.get("blockReason")
    if block_reason:
        return f"prompt_blocked:{block_reason}"

    candidates = data.get("candidates", [])
    if not candidates:
        return "empty_candidates"

    finish = candidates[0].get("finishReason", "")
    if finish in ("SAFETY", "RECITATION", "BLOCKLIST", "PROHIBITED_CONTENT", "SPII", "MALICIOUS"):
        return f"candidate_blocked:{finish}"

    return None


__all__ = [
    "GEMINI_THINKING_LEVEL_MAP",
    "_check_gemini_block",
    "_gemini_stream_parser",
    "_sanitize_schema_for_gemini",
    "resolve_gemini_thinking_level",
    "supports_gemini_xhigh_thinking",
]
