# ==============================================================================
# File: gateway/omnichannel_streamer.py
# ==============================================================================

"""Backward-compatible re-export of canonical core.streaming.omnichannel_streamer."""

from monika.core.streaming.omnichannel_streamer import (
    OmnichannelStreamer,
    balance_code_fences,
    scrub_thinking_tokens,
)

__all__ = [
    "OmnichannelStreamer",
    "balance_code_fences",
    "scrub_thinking_tokens",
]
