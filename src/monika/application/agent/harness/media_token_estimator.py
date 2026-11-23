# ==============================================================================
# Package: monika.application.agent.harness
# File: media_token_estimator.py
# ==============================================================================

"""
Multimodal Media Token Estimator & Historical Chart Offloader.
Estimates image/vision block token footprints using tile/dimension sizing and
offloads aged visual payloads beyond the recent turn retention window.
"""

from __future__ import annotations

from typing import Any, Dict, List

DEFAULT_IMAGE_TOKENS: int = 1024
MIN_IMAGE_TILE_TOKENS: int = 85
MAX_IMAGE_TOKENS: int = 4096
TILE_PIXELS_PER_UNIT: int = 750


class MediaTokenEstimator:
    """Estimates vision/media token consumption and offloads historical chart images."""

    @staticmethod
    def is_image_block(block: Any) -> bool:
        """Return True if a content block represents a vision/image payload."""
        if not isinstance(block, dict):
            return False
        b_type = block.get("type")
        return b_type in ("image", "image_url", "input_image") or "inline_data" in block or "image_url" in block

    @staticmethod
    def estimate_image_block_tokens(block: Dict[str, Any]) -> int:
        """Estimate token footprint for a vision block (width*height/750 with 85-token floor)."""
        if not isinstance(block, dict):
            return DEFAULT_IMAGE_TOKENS

        width = block.get("width")
        height = block.get("height")
        if (
            isinstance(width, int)
            and not isinstance(width, bool)
            and isinstance(height, int)
            and not isinstance(height, bool)
            and width > 0
            and height > 0
        ):
            tiled = (width * height) // TILE_PIXELS_PER_UNIT + MIN_IMAGE_TILE_TOKENS
            return max(MIN_IMAGE_TILE_TOKENS, min(MAX_IMAGE_TOKENS, tiled))

        img_url = block.get("image_url")
        if isinstance(img_url, dict):
            url_str = str(img_url.get("url") or "")
            if url_str.startswith("data:image/"):
                return max(512, min(2048, len(url_str) // 512))
            if url_str:
                return DEFAULT_IMAGE_TOKENS

        source = block.get("source")
        if isinstance(source, dict):
            data_str = str(source.get("data") or "")
            if data_str:
                return max(512, min(2048, len(data_str) // 512))

        inline_data = block.get("inline_data")
        if isinstance(inline_data, dict):
            data_str = str(inline_data.get("data") or "")
            if data_str:
                return max(512, min(2048, len(data_str) // 512))

        return DEFAULT_IMAGE_TOKENS

    @classmethod
    def estimate_message_tokens(cls, msg: Dict[str, Any]) -> int:
        """Estimate token usage of a single chat message including multimodal image blocks."""
        if not isinstance(msg, dict):
            return max(1, len(str(msg)) // 4) if msg else 0

        content = msg.get("content", "")
        total = 0
        if isinstance(content, str):
            total += len(content) // 4
        elif isinstance(content, list):
            for block in content:
                if isinstance(block, dict):
                    if cls.is_image_block(block):
                        total += cls.estimate_image_block_tokens(block)
                    else:
                        text_part = block.get("text") or block.get("content") or block.get("thinking") or ""
                        if isinstance(text_part, str):
                            total += len(text_part) // 4
                        elif text_part is not None:
                            total += len(str(text_part)) // 4
                else:
                    total += len(str(block)) // 4

        tool_calls = msg.get("tool_calls")
        if tool_calls:
            total += len(str(tool_calls)) // 4

        return max(1, total) if (content or tool_calls) else 0

    @classmethod
    def estimate_messages_tokens(cls, messages: List[dict]) -> int:
        """Estimate aggregate token load across a conversation message list."""
        return sum(cls.estimate_message_tokens(m) for m in messages)

    @staticmethod
    def estimate_messages_chars(messages: List[dict]) -> int:
        """Compute deterministic serialized content character footprint across messages."""
        return sum(len(str(m.get("content", ""))) for m in messages)

    @classmethod
    def offload_historical_charts(cls, messages: List[dict], retain_recent_turns: int = 2) -> List[dict]:
        """Strip heavy base64 image/chart payloads older than `retain_recent_turns` assistant turns."""
        if not messages:
            return messages

        assistant_indices = [i for i, m in enumerate(messages) if m.get("role") == "assistant"]
        cutoff_idx = assistant_indices[-retain_recent_turns] if len(assistant_indices) >= retain_recent_turns else 0

        processed: List[dict] = []
        for i, msg in enumerate(messages):
            if i >= cutoff_idx:
                processed.append(msg)
                continue

            content = msg.get("content")
            if isinstance(content, list):
                new_blocks: List[Any] = []
                has_image = False
                for b in content:
                    if isinstance(b, dict) and (b.get("type") in ("image", "image_url") or "inline_data" in b):
                        has_image = True
                        new_blocks.append(
                            {
                                "type": "text",
                                "text": "[CHART/IMAGE OFFLOADED: Historical technical chart visual offloaded to conserve token budget]",
                            }
                        )
                    else:
                        new_blocks.append(b)
                if has_image:
                    cloned = dict(msg)
                    cloned["content"] = new_blocks
                    processed.append(cloned)
                else:
                    processed.append(msg)
            else:
                processed.append(msg)

        return processed


def offload_historical_charts(messages: List[dict], retain_recent_turns: int = 2) -> List[dict]:
    """
    Strips heavy base64 image / chart payloads from turns older than `retain_recent_turns`
    assistant turns, replacing them with a compact text description to avoid multimodal context sinks.
    """
    return MediaTokenEstimator.offload_historical_charts(messages, retain_recent_turns=retain_recent_turns)


__all__ = [
    "DEFAULT_IMAGE_TOKENS",
    "MAX_IMAGE_TOKENS",
    "MIN_IMAGE_TILE_TOKENS",
    "MediaTokenEstimator",
    "TILE_PIXELS_PER_UNIT",
    "offload_historical_charts",
]
