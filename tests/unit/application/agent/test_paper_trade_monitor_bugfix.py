"""Regression test for Bug #12: paper_trade_monitor crashes logging non-dict closed[:5] entries."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from monika.application.agent.monitors import paper_trade_monitor as ptm_mod
from monika.application.analytics import news_classification_tracker as nct_mod
from monika.application.analytics import paper_tracker as pt_mod
from monika.application.calibration import decision_calibrator as dc_mod
from monika.application.calibration import prescreen_calibrator as pc_mod
from monika.core.container import ServiceContainer
from monika.domain.ports.agent_runtime_store_port import AgentRuntimeStorePort


class _DummyTx:
    async def __aenter__(self) -> object:
        return SimpleNamespace()

    async def __aexit__(self, *_a: object) -> None:
        return None


@pytest.mark.asyncio
async def test_paper_trade_monitor_skips_non_dict_in_closed_head_log(monkeypatch: pytest.MonkeyPatch) -> None:
    container = ServiceContainer.get_instance()
    had_a = container.has("agent_runtime_store")
    prev_a = container.get("agent_runtime_store") if had_a else None
    fake_ar = MagicMock(spec=AgentRuntimeStorePort)
    fake_ar.open_tx = lambda: _DummyTx()
    container.register_instance("agent_runtime_store", fake_ar)

    shutdown_evt = asyncio.Event()
    monkeypatch.setattr(pc_mod, "resolve_pending_prescreen_logs", AsyncMock())
    monkeypatch.setattr(nct_mod, "resolve_pending_news_outcomes", AsyncMock())
    monkeypatch.setattr(
        pt_mod.PaperTracker,
        "check_and_close_trades",
        AsyncMock(return_value=["malformed-entry", {"symbol": "EURUSD", "exit_reason": "tp", "pnl_usd": 12.0}]),
    )
    fake_cal = SimpleNamespace(refit_all_from_observations=lambda: None, save_to_store=AsyncMock())
    monkeypatch.setattr(dc_mod, "get_decision_calibrator", lambda: fake_cal)
    monkeypatch.setattr(dc_mod, "record_closed_trade_decision_outcomes", lambda *_a, **_k: True)
    eval_pending = AsyncMock(side_effect=lambda _s, **_k: shutdown_evt.set())
    monkeypatch.setattr(ptm_mod, "evaluate_manual_paper_pending_orders", eval_pending)

    agent = SimpleNamespace(settings={}, shutdown_event=shutdown_evt, _warmup_complete=None, cycle_scheduler=None)
    try:
        await asyncio.wait_for(ptm_mod.run_paper_trade_monitor(agent), timeout=3.0)
    finally:
        if had_a and prev_a is not None:
            container.register_instance("agent_runtime_store", prev_a)

    assert eval_pending.await_count == 1
    assert fake_cal.save_to_store.await_count == 1
