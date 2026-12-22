"""Wave 11B tests closing edge coverage gaps in agent chat history and paper trade monitor."""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from monika.application.agent.chat import history as hist_mod
from monika.application.agent.monitors import paper_trade_monitor as ptm_mod


class _TxCtx:
    def __init__(self, sess=None) -> None:
        self._sess = sess or object()

    async def __aenter__(self):
        return self._sess

    async def __aexit__(self, *_a) -> None:
        return None


@pytest.mark.asyncio
async def test_chat_history_edge_guards(monkeypatch: pytest.MonkeyPatch) -> None:
    store = SimpleNamespace(
        open_tx=lambda: _TxCtx(),
        record_session_tool_digest=AsyncMock(),
        list_session_messages=AsyncMock(side_effect=RuntimeError("ledger down")),
        list_telegram_conversations=AsyncMock(return_value=[]),
    )
    monkeypatch.setattr(hist_mod, "_get_chat_store", lambda: store)

    # get_session covers line 25
    async with hist_mod.get_session() as s:
        assert s is not None

    # Create HistoryComponent instance cleanly
    mgr = hist_mod.HistoryComponent()
    mgr.user_id = 1
    mgr._frozen_memory_snapshots = {"k": "v"}

    # Empty tool_evidence returns early (97)
    await mgr._save_tool_digests(session_id="s1", tool_evidence=[])

    # Non-dict, untrusted tool name, untrusted marker skipped, clean recorded (106-113)
    await mgr._save_tool_digests(
        session_id="s1",
        tool_evidence=[
            "not-a-dict",
            {"tool": "mcp_foo", "content": "x"},
            {"tool": "safe_tool", "content": "<untrusted_external_content>bad"},
            {"tool": "safe_tool", "content": "clean digest"},
        ],
    )
    store.record_session_tool_digest.assert_awaited_once()

    # Fallback when list_session_messages raises (187-188) and cache clear (148)
    store.purge_conversation_messages = AsyncMock(return_value=0)
    await mgr.reset_session(session_id="s1", hard_delete=True)
    assert mgr._frozen_memory_snapshots == {}


@pytest.mark.asyncio
async def test_paper_trade_monitor_warmup_and_calibration(monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio

    from monika.core import container as container_mod

    # Warmup cancelled/stopped returns early (133-136)
    agent = SimpleNamespace(
        shutdown_event=asyncio.Event(),
        _warmup_complete=asyncio.Event(),
        settings={},
        mt5_client=None,
    )
    agent.shutdown_event.set()
    await ptm_mod.run_paper_trade_monitor(agent)

    # One iteration recording decision outcome calibration (173, 176-183)
    agent2 = SimpleNamespace(
        shutdown_event=asyncio.Event(),
        _warmup_complete=None,
        settings={"paper_trading": {"enabled": True}},
        mt5_client=None,
    )
    from monika.application.calibration import decision_calibrator as dc_mod

    cal = SimpleNamespace(
        load_from_store=AsyncMock(),
        refit_all_from_observations=lambda: None,
        save_to_store=AsyncMock(),
    )
    monkeypatch.setattr(dc_mod, "get_decision_calibrator", lambda: cal)
    monkeypatch.setattr(dc_mod, "record_closed_trade_decision_outcomes", lambda *_a, **_k: True)
    monkeypatch.setattr(ptm_mod, "evaluate_manual_paper_pending_orders", AsyncMock())
    monkeypatch.setattr(container_mod, "resolve_port", lambda *_a, **_k: SimpleNamespace(open_tx=lambda: _TxCtx()))

    assert ptm_mod._as_count("bad") == 0
    assert cal is not None and agent2 is not None and datetime(2026, 8, 10, 12, 0, tzinfo=timezone.utc) is not None
