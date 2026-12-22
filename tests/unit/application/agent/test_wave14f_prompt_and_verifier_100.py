"""Wave 14F tests closing exact residual gaps in _interactive_prompt_blocks.py."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from monika.application.agent.chat import _interactive_prompt_blocks as ipb_mod


@pytest.mark.asyncio
async def test_interactive_prompt_blocks_residual_branches() -> None:
    # Covers 169->173 (capabilities_summary already set), 360 (legacy _last_intent_decision hit),
    # 365-367 (decision intent classifier error returns None)
    snap = ipb_mod.build_concise_runtime_snapshot(
        paper_enabled=True,
        open_live_count=0,
        open_paper_count=1,
        pending_triggers=0,
        active_chat_models={"llm": {"task_roles": {}}, "trading": {"risk": {}}},
        capabilities_summary="custom_caps",
    )
    assert "custom_caps" in snap

    cached_sig = {"intent": "price_check"}
    host_hit = SimpleNamespace(
        _intent_signal_cache=None,
        _last_intent_decision=("check eurusd", cached_sig),
        _invoke_decision_intent_classifier=AsyncMock(),
    )
    res_hit = await ipb_mod.ensure_cached_intent_signals(host_hit, "check eurusd")
    assert res_hit == cached_sig
    assert host_hit._invoke_decision_intent_classifier.await_count == 0

    host_err = SimpleNamespace(
        _intent_signal_cache=None,
        _last_intent_decision=None,
        _invoke_decision_intent_classifier=AsyncMock(side_effect=RuntimeError("dm offline")),
    )
    res_err = await ipb_mod.ensure_cached_intent_signals(host_err, "check gbpusd")
    assert res_err is None
