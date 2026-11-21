# ==============================================================================
# File: tests/gateway/test_omnichannel_stream.py
# ==============================================================================

"""
Unit Test Suite for Stage 9:
Omni-Channel Gateway, OmnichannelStreamer, and Code Fence Balancing.
"""

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

from monika.interfaces.gateway.omnichannel_streamer import (
    OmnichannelStreamer,
    balance_code_fences,
)


def test_balance_code_fences_clean():
    t1 = "EURUSD is breaking out above resistance."
    assert balance_code_fences(t1) == t1

    t2 = "Here is the code:\n```python\nprint('hello')\n```\nAll done."
    assert balance_code_fences(t2) == t2


def test_balance_code_fences_unclosed():
    t1 = "Generating signal:\n```python\ndef buy():\n    return True"
    balanced = balance_code_fences(t1)
    assert balanced.endswith("\n```")
    assert balanced.count("```") == 2


@pytest.mark.asyncio
async def test_omnichannel_streamer_accumulate_and_finish():
    sent_bubbles = []

    async def _mock_send(txt: str):
        msg = MagicMock()
        msg.text = txt
        msg.edit_text = AsyncMock()
        sent_bubbles.append(msg)
        return msg

    streamer = OmnichannelStreamer(
        send_message_fn=_mock_send,
        initial_interval=0.05,
        max_chars_per_message=200,
    )

    await streamer.feed_token("Calculating ")
    await streamer.feed_token("Kelly: ")
    await asyncio.sleep(0.06)

    await streamer.feed_token("f* = 0.12")
    final_text = await streamer.finish()

    assert "Calculating Kelly: f* = 0.12" in final_text
    assert len(sent_bubbles) >= 1
