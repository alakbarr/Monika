"""Backward-compatible re-export facade delegating to `monika.core.llm.caveman_compressor`."""

from monika.core.llm.caveman_compressor import (
    compress_tool_payload,
)

__all__ = [
    "compress_tool_payload",
]
