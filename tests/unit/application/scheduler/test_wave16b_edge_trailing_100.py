"""Wave 16B tests closing exact residual gaps in _edge_strategy_evaluators, _trailing_stop_evaluators, and _trailing_stop_helpers."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from monika.application.scheduler import _edge_strategy_evaluators as ese_mod
from monika.application.scheduler import _trailing_stop_evaluators as tse_mod
from monika.application.scheduler import _trailing_stop_helpers as tsh_mod
from monika.application.scheduler import edge_strategy_runner as esr_mod


@pytest.mark.asyncio
async def test_edge_strategy_evaluators_equity_conflict_and_cognitive_audit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Covers _edge_strategy_evaluators.py: 55->58 (non-equity remains after conflict strip),
    # 441-443 (non-dict or invalid JSON specialist_biases_json reset to {})
    cands = [
        SimpleNamespace(strategy_id="connors_rsi2_equity", direction="buy", confidence=0.8),
        SimpleNamespace(strategy_id="equity_gap_fade_bear_short", direction="sell", confidence=0.8),
        SimpleNamespace(strategy_id="index_ibs_pullback", direction="buy", confidence=0.8),
    ]
    runner_arb = SimpleNamespace(settings={}, _signal_cooldowns={}, _materialize_and_route=AsyncMock())
    await ese_mod.arbitrate_and_route_candidates(
        runner_arb,
        SimpleNamespace(),
        "AAPL.US",
        cands,
        1.0,
        None,
    )
    assert runner_arb._materialize_and_route.await_count == 1

    # 441-443: bad JSON and non-dict JSON on cognitive_audit inside materialize_and_route
    from monika.application.analysis.arbitration import signal_arbitrator as sa_mod
    from monika.core.container import ServiceContainer
    from monika.domain.ports.scheduler_risk_store_port import SchedulerRiskStorePort
    from unittest.mock import MagicMock

    class _FakeAnalysis:
        def __init__(self, spec_val: str) -> None:
            self.id = 1
            self.specialist_biases_json = spec_val

    added: list[_FakeAnalysis] = []
    spec_vals = iter(["[]", "{bad-json"])
    fake_store = MagicMock(spec=SchedulerRiskStorePort)
    fake_store.get_latest_vix_close = AsyncMock(return_value=18.0)
    fake_store.get_latest_llm_analysis_payload = AsyncMock(return_value=None)
    fake_store.build_edge_asset_analysis = lambda **_k: _FakeAnalysis(next(spec_vals))

    monkeypatch.setattr(ese_mod, "run_penta_calendar_and_cognitive_audit", AsyncMock(return_value=(False, {})))

    monkeypatch.setattr(
        sa_mod.SignalArbitrator,
        "arbitrate",
        AsyncMock(
            return_value=SimpleNamespace(
                decision="buy", confidence=0.8, risk_multiplier=1.0, selected_source="q", arbitration_reason="ok"
            )
        ),
    )
    monkeypatch.setattr(esr_mod, "attach_quant_scorecard", lambda *_a, **_k: None)
    monkeypatch.setattr(esr_mod, "build_quant_scorecard", lambda **_k: SimpleNamespace())
    monkeypatch.setattr(
        esr_mod.StrategyRegistry, "get_tier", staticmethod(lambda _sid, symbol=None: SimpleNamespace(value="TIER_1"))
    )

    container = ServiceContainer.get_instance()
    had_st = container.has("scheduler_risk_store")
    prev_st = container.get("scheduler_risk_store") if had_st else None
    container.register_instance("scheduler_risk_store", fake_store)

    class _Sess:
        def add(self, obj: object) -> None:
            added.append(obj)

        async def flush(self) -> None:
            return None

    sig = SimpleNamespace(
        strategy_id="index_ibs_pullback",
        symbol="US500",
        direction="buy",
        confidence=0.8,
        entry_price=5000.0,
        stop_loss=4950.0,
        take_profit=5100.0,
        rationale="r",
        timeframe="H1",
        meta={"regime": "TREND", "cognitive_audit": {"ok": True}, "macro_gate_exempt": True},
        tags=[],
        paired_leg=None,
    )
    runner = SimpleNamespace(settings={}, _emit_or_route_analysis=AsyncMock(), execution_service=None)
    try:
        await ese_mod.materialize_and_route(runner, _Sess(), sig, regime_dict={"regime": "TREND"})
        await ese_mod.materialize_and_route(runner, _Sess(), sig, regime_dict={"regime": "TREND"})
    finally:
        if had_st and prev_st is not None:
            container.register_instance("scheduler_risk_store", prev_st)
    assert len(added) == 2
    assert '"cognitive_audit"' in added[0].specialist_biases_json
    assert '"cognitive_audit"' in added[1].specialist_biases_json


@pytest.mark.asyncio
async def test_trailing_stop_evaluators_and_helpers_edge_branches(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Covers _trailing_stop_evaluators.py: 126->129 (opened_at None), 245 (LONDON_GOLD_INTRADAY_MODE), 253 (d1_atr_trail)
    # Covers _trailing_stop_helpers.py: 477 (shared_done skips close_fn), 488->490 (shared_done None skipped),
    # 558-559 (real-module sqlalchemy session path in _sync_paper_trade_sl)
    now = datetime(2026, 8, 10, 12, 0, tzinfo=timezone.utc)
    pos = SimpleNamespace(
        id=1,
        mt5_ticket=501,
        symbol="XAUUSD",
        direction="buy",
        entry_price=2400.0,
        sl=2390.0,
        tp=2420.0,
        volume=0.2,
        opened_at=None,
        is_paper=False,
        analysis_id=77,
    )
    fake_tsm = SimpleNamespace(
        clock=SimpleNamespace(now=lambda: now),
        LONDON_GOLD_INTRADAY_MODE="london_gold_intraday",
        R_TRAILING_MODES=("r_ratchet",),
        _trade_store=lambda: SimpleNamespace(),
        logger=SimpleNamespace(
            debug=lambda *_a, **_k: None, info=lambda *_a, **_k: None, warning=lambda *_a, **_k: None
        ),
        get_session=None,
    )
    monkeypatch.setattr(
        tse_mod,
        "parse_trailing_override",
        lambda *_a, **_k: ({"mode": "london_gold_intraday"}, 0.0, 0.0, 1.0, 1.0),
    )
    monkeypatch.setattr(tse_mod, "resolve_live_price", AsyncMock(return_value=2405.0))
    monkeypatch.setattr(tse_mod, "eval_london_gold_intraday", AsyncMock(return_value=(None, None, None, {"ok": 1})))
    monkeypatch.setattr(tse_mod, "eval_d1_atr_trail", AsyncMock(return_value={"ok": 2}))

    from monika.application.scheduler import trailing_stop_manager as tsm_mod

    monkeypatch.setattr(tsm_mod, "clock", SimpleNamespace(now=lambda: now))
    monkeypatch.setattr(tsm_mod, "LONDON_GOLD_INTRADAY_MODE", "london_gold_intraday")
    monkeypatch.setattr(tsm_mod, "R_TRAILING_MODES", ("r_ratchet",))
    container_ts = None
    from monika.core.container import ServiceContainer
    from monika.domain.ports.scheduler_trade_store_port import SchedulerTradeStorePort
    from unittest.mock import MagicMock

    container_ts = ServiceContainer.get_instance()
    had_ts = container_ts.has("scheduler_trade_store")
    prev_ts = container_ts.get("scheduler_trade_store") if had_ts else None
    container_ts.register_instance("scheduler_trade_store", MagicMock(spec=SchedulerTradeStorePort))
    try:
        out_eval = await tse_mod.check_position(SimpleNamespace(settings={}), SimpleNamespace(), pos)
    finally:
        if had_ts and prev_ts is not None:
            container_ts.register_instance("scheduler_trade_store", prev_ts)
    assert out_eval == {"ok": 1}

    out_lg = await tse_mod.evaluate_custom_exit_mode(
        SimpleNamespace(settings={}),
        session=SimpleNamespace(),
        pos=pos,
        override_cfg={"mode": "london_gold_intraday"},
        current_price=2405.0,
        entry=2400.0,
        current_sl=2390.0,
        atr=5.0,
    )
    assert out_lg[3] == {"ok": 1}

    out_d1 = await tse_mod.evaluate_custom_exit_mode(
        SimpleNamespace(settings={}),
        session=SimpleNamespace(),
        pos=pos,
        override_cfg={"mode": "d1_atr_trail"},
        current_price=2405.0,
        entry=2400.0,
        current_sl=2390.0,
        atr=5.0,
    )
    assert out_d1 == {"ok": 2}

    from monika.core.risk import trailing_math as tm_mod

    monkeypatch.setattr(
        tm_mod,
        "compute_partial_tp1_plan",
        lambda **_k: {
            "triggered": True,
            "should_partial_close": True,
            "partial_lots": 0.1,
            "be_sl": 2400.5,
            "runner_lots": 0.1,
        },
    )
    persisted_seq = iter([False, True])
    monkeypatch.setattr(tsh_mod, "is_partial_tp1_persisted", lambda _p: next(persisted_seq, False))
    monkeypatch.setattr(tsh_mod, "mark_partial_tp1_persisted", lambda *_a, **_k: None)
    close_fn = AsyncMock(return_value={"success": True})
    mgr_done = SimpleNamespace(
        settings={"trading": {"risk": {"partial_tp1_enabled": True}}},
        partial_tp_enabled=True,
        _partial_tp1_done_tickets=set(),
        execution_service=SimpleNamespace(close_position_by_ticket=close_fn),
        get_ticket_lock=lambda _t: asyncio.Lock(),
    )
    sl_r1, _ = await tsh_mod.process_config_partial_tp1(
        fake_tsm, mgr_done, pos, 2400.0, 2405.0, 2390.0, 2390.0, "r", 5.0
    )
    assert sl_r1 == 2390.0 and close_fn.await_count == 0

    monkeypatch.setattr(tsh_mod, "is_partial_tp1_persisted", lambda _p: False)
    mgr_no_shared = SimpleNamespace(
        settings={"trading": {"risk": {"partial_tp1_enabled": True}}},
        partial_tp_enabled=True,
        _partial_tp1_done_tickets=set(),
        execution_service=SimpleNamespace(close_position_by_ticket=close_fn),
        get_ticket_lock=lambda _t: asyncio.Lock(),
    )
    sl_r2, _ = await tsh_mod.process_config_partial_tp1(
        fake_tsm, mgr_no_shared, pos, 2400.0, 2405.0, 2390.0, 2390.0, "r", 5.0
    )
    assert sl_r2 == 2400.5 and close_fn.await_count == 1

    from monika.application.analytics import paper_tracker as pt_mod

    upd_sl = AsyncMock()
    monkeypatch.setattr(pt_mod.PaperTracker, "update_paper_trade_sl", upd_sl)

    class _FakeSaSession:
        __module__ = "sqlalchemy.ext.asyncio.session"

        async def commit(self) -> None:
            return None

    class _SessionCtx:
        async def __aenter__(self) -> _FakeSaSession:
            return _FakeSaSession()

        async def __aexit__(self, *_a: object) -> None:
            return None

    fake_tsm.get_session = lambda **_k: _SessionCtx()
    await tsh_mod._sync_paper_trade_sl(fake_tsm, SimpleNamespace(settings={}), _FakeSaSession(), pos, 2401.0)
    assert upd_sl.await_count == 1
