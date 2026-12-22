"""Wave 11B tests closing edge coverage gaps in schedulers and trailing stop manager."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from monika.application.scheduler import edge_strategy_runner as esr_mod
from monika.application.scheduler import macro_data_scheduler as mds_mod
from monika.application.scheduler import trailing_stop_manager as tsm_mod


class _TxCtx:
    def __init__(self, sess=None) -> None:
        self._sess = sess or SimpleNamespace(commit=AsyncMock())

    async def __aenter__(self):
        return self._sess

    async def __aexit__(self, *_a) -> None:
        return None


@pytest.mark.asyncio
async def test_edge_strategy_runner_and_macro_scheduler_edges(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # EdgeStrategyRunner: bad JSON quant_universe_file (294-295)
    bad_json = tmp_path / "bad_universe.json"
    bad_json.write_text("{not valid json", encoding="utf-8")
    runner = esr_mod.EdgeStrategyRunner(
        settings={"trading": {"edge_strategy": {"quant_universe_file": str(bad_json)}}},
    )
    assert runner._resolve_quant_universe_list({"quant_universe_file": str(bad_json)}) == []

    # Recovery event wait cancelled returns early (94)
    runner.recovery_event = asyncio.Event()
    runner._stop_event = asyncio.Event()
    runner._stop_event.set()
    await runner.start()

    # TimesFM 3-frame MR gate: None class / missing method / exception fallback (587, 590, 595-597)
    from monika.domain.ports import runtime_ports as rp_mod

    pending = [(1.0, 0.7, "AAPL", [], 100.0, None)]
    monkeypatch.setattr(rp_mod, "get_timesfm_engine", lambda: None)
    assert await runner._apply_timesfm_3frame_gate(None, pending) == pending
    monkeypatch.setattr(rp_mod, "get_timesfm_engine", lambda: lambda _s: SimpleNamespace())
    assert await runner._apply_timesfm_3frame_gate(None, pending) == pending
    monkeypatch.setattr(rp_mod, "get_timesfm_engine", lambda: (_ for _ in ()).throw(RuntimeError("tfm fail")))
    assert await runner._apply_timesfm_3frame_gate(None, pending) == pending

    # MacroDataScheduler: weekend VIX catch-up when DB VIX is >48h stale (164-190)
    sched = mds_mod.MacroDataScheduler(settings={})
    sched.fetch_timeout_secs = 5.0
    sched._weekend_vix_checked = False
    stale_vix_dt = datetime(2026, 8, 1, 0, 0)
    from monika.core import container as container_mod

    monkeypatch.setattr(mds_mod, "is_forex_market_closed", lambda _dt: True)
    monkeypatch.setattr(mds_mod, "get_session", lambda **_k: _TxCtx())
    monkeypatch.setattr(
        mds_mod,
        "_ingestion_port",
        lambda: SimpleNamespace(
            create_macro_fetcher=lambda *_a, **_k: SimpleNamespace(fetch=AsyncMock(return_value=3))
        ),
    )
    monkeypatch.setattr(
        container_mod,
        "resolve_port",
        lambda *_a, **_k: SimpleNamespace(get_latest_vix=AsyncMock(return_value=SimpleNamespace(date=stale_vix_dt))),
    )
    res = await sched.refresh_macro_data()
    assert isinstance(res, dict)


@pytest.mark.asyncio
async def test_trailing_stop_manager_deferred_flush_and_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    mgr = tsm_mod.TrailingStopManager(settings={})
    mgr._defer_db_writes = True
    mgr._deferred_override_updates = []
    mgr._deferred_close_syncs = [
        {"pos": SimpleNamespace(id=1), "exit_price": 1.1, "reason": "tp", "now_utc": datetime.now(timezone.utc)}
    ]
    mgr._deferred_paper_sl_syncs = [(10, 1.09)]
    mgr._apply_paper_close_to_tx = AsyncMock()
    monkeypatch.setattr(tsm_mod, "get_session", lambda **_k: _TxCtx())
    from monika.application.analytics import paper_tracker as pt_mod

    monkeypatch.setattr(
        pt_mod.PaperTracker,
        "update_paper_trade_sl",
        AsyncMock(side_effect=RuntimeError("sl sync err")),
    )
    store = SimpleNamespace(update_position_trailing_override=AsyncMock())
    await mgr._flush_deferred_writes(store)
    mgr._apply_paper_close_to_tx.assert_awaited_once()
