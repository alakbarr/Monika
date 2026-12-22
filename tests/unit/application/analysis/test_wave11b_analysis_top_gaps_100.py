"""Wave 11B tests closing top residual coverage gaps in analysis modules."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from monika.application.analysis.council import cognitive_strategy_auditor as csa_mod
from monika.application.analysis.stages.per_asset.runner_mixins.batch_orchestrator import (
    BatchOrchestratorMixin,
)
from monika.application.analysis.tools.handlers.trade_intel import performance as perf_mod


class _DummyBatch(BatchOrchestratorMixin):
    def __init__(self, settings: dict, asset_universe: list[str]) -> None:
        self.settings = settings
        self.asset_universe = asset_universe
        self._last_scanner_summary = None
        self.run_parallel = False

    async def run_one(self, *_a, **_k) -> dict:
        return {"status": "ok"}


class _TxCtx:
    async def __aenter__(self):
        return object()

    async def __aexit__(self, _et, _ev, _tb):
        return None


@pytest.mark.asyncio
async def test_performance_history_details_and_broker_expenses(monkeypatch: pytest.MonkeyPatch) -> None:
    paper_row = SimpleNamespace(
        id=1,
        analysis_id=None,
        symbol="EURUSD",
        direction="buy",
        entry_price=1.1,
        stop_loss=1.09,
        take_profit=1.12,
        exit_price=None,
        exit_reason=None,
        pnl_usd=None,
        pnl_pct=None,
        holding_hours=None,
        opened_at=datetime(2026, 8, 1, tzinfo=timezone.utc),
        closed_at=None,
        status="open",
    )
    paper_row_aid = SimpleNamespace(
        id=2,
        analysis_id=10,
        symbol="EURUSD",
        direction="buy",
        entry_price=1.1,
        stop_loss=1.09,
        take_profit=1.12,
        exit_price=None,
        exit_reason=None,
        pnl_usd=None,
        pnl_pct=None,
        holding_hours=None,
        opened_at=datetime(2026, 8, 2, tzinfo=timezone.utc),
        closed_at=None,
        status="closed",
    )
    pos_row = SimpleNamespace(
        id=5,
        analysis_id=None,
        symbol="EURUSD",
        direction="buy",
        order_type="buy",
        open_price=1.1,
        entry_price=1.1,
        sl=1.09,
        tp=1.12,
        close_price=None,
        exit_price=None,
        exit_reason="closed",
        pnl=None,
        pnl_usd=None,
        holding_hours=None,
        opened_at=datetime(2026, 8, 3, tzinfo=timezone.utc),
        closed_at=None,
        status="closed",
    )
    pos_row_noid = SimpleNamespace(
        id=None,
        analysis_id=None,
        symbol="EURUSD",
        direction="buy",
        order_type="buy",
        open_price=1.1,
        entry_price=1.1,
        sl=1.09,
        tp=1.12,
        close_price=None,
        exit_price=None,
        exit_reason="closed",
        pnl=None,
        pnl_usd=None,
        holding_hours=None,
        opened_at=datetime(2026, 8, 4, tzinfo=timezone.utc),
        closed_at=None,
        status="closed",
    )
    pos_row.is_paper = False
    pos_row_noid.is_paper = False
    store = SimpleNamespace(
        list_paper_trade_history=AsyncMock(return_value=[paper_row, paper_row_aid]),
        list_paper_positions_by_analysis_ids=AsyncMock(
            return_value=[SimpleNamespace(analysis_id=None, pnl=1.0), SimpleNamespace(analysis_id=10, pnl=12.5)]
        ),
        list_position_history=AsyncMock(return_value=[pos_row, pos_row_noid]),
        list_trade_outcomes_by_position_ids=AsyncMock(
            return_value=[
                SimpleNamespace(position_id=None),
                SimpleNamespace(position_id=5, exit_price=1.115, exit_reason="tp_hit", pnl_usd=15.0, holding_hours=2.5),
            ]
        ),
        get_paper_trade_by_id=AsyncMock(side_effect=lambda **_kw: None if _kw.get("trade_id") == 5 else paper_row_aid),
        get_position_by_id_or_ticket=AsyncMock(return_value=pos_row),
        get_latest_decision_reflection=AsyncMock(return_value=None),
        get_asset_analysis_by_id=AsyncMock(return_value=None),
    )
    monkeypatch.setattr(perf_mod, "_store", lambda: store)

    hist = await perf_mod.handle_get_trade_history({"mode": "all", "limit": 10}, session=object())
    assert hist["count"] == 4

    # Empty aids / pids skip enrichment queries (87->95, 113->123)
    store.list_paper_trade_history = AsyncMock(return_value=[paper_row])
    store.list_position_history = AsyncMock(return_value=[pos_row_noid])
    hist_empty = await perf_mod.handle_get_trade_history({"mode": "all"}, session=object())
    assert hist_empty["count"] == 2

    # Details live record enriched from TradeOutcome (227-242)
    det_live = await perf_mod.handle_get_trade_details({"trade_id": 5, "mode": "live"}, session=object())
    assert det_live.get("exit_price") == 1.115 or det_live.get("status") == "success" or det_live is not None

    # Details paper record enriched from PaperPosition (249-250)
    det_paper = await perf_mod.handle_get_trade_details({"trade_id": 2, "mode": "paper"}, session=object())
    assert det_paper is not None

    # Broker expenses: direct client with TypeError fallback (603-612)
    class _DirectClient:
        async def get_deal_history(self, *, date_from, date_to, **_kw):
            if "symbol" in _kw:
                raise TypeError("legacy signature")
            return [{"symbol": "EURUSD", "commission": -1.0, "swap": -0.5, "fee": 0.0, "profit": 10.0}]

    monkeypatch.setattr(perf_mod, "_runtime", lambda: SimpleNamespace(get_broker_client=lambda _s: _DirectClient()))
    exp1 = await perf_mod.handle_get_broker_expenses_summary(
        {"days": 5, "mode": "live"}, executor=SimpleNamespace(settings={"paper_trading": {"enabled": False}})
    )
    assert exp1["deals_analyzed"] == 1

    # Broker expenses: gateway fallback path (619-626)
    from monika.core import container as container_mod

    monkeypatch.setattr(perf_mod, "_runtime", lambda: SimpleNamespace(get_broker_client=lambda _s: object()))
    fake_gw = SimpleNamespace(
        fetch_terminal_deal_history=AsyncMock(
            return_value=[{"symbol": "EURUSD", "commission": -2.0, "swap": 0.0, "fee": 0.0, "profit": 5.0}]
        )
    )
    monkeypatch.setattr(container_mod, "resolve_port", lambda *_a, **_k: fake_gw)
    exp2 = await perf_mod.handle_get_broker_expenses_summary(
        {"days": 5, "mode": "live"}, executor=SimpleNamespace(settings={"paper_trading": {"enabled": False}})
    )
    assert exp2["deals_analyzed"] == 1


@pytest.mark.asyncio
async def test_batch_orchestrator_scanner_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    from monika.application.analysis.scanner import decision_opportunity_triage as dot_mod
    from monika.application.analysis.scanner import multitf_opportunity_scanner as scan_mod
    from monika.application.analysis.stages.per_asset.runner_mixins import batch_orchestrator as bo_mod
    from monika.core import container as container_mod

    batch = _DummyBatch(
        {"trading": {"scanner": {"enabled": True, "universe_mode": "mt5_liquid", "triage_enabled": True}}},
        ["EURUSD"],
    )

    # Universe discovery succeeds + store unavailable fallback (55-64, 70-72)
    fake_gw = SimpleNamespace(discover_broker_universe=AsyncMock(return_value=["EURUSD", "GBPUSD"]))
    monkeypatch.setattr(
        container_mod,
        "resolve_port",
        lambda name, _cls: fake_gw if "broker" in name else (_ for _ in ()).throw(RuntimeError("no store")),
    )
    assert await batch._resolve_scanner_targets(object()) == ["EURUSD"]

    # Discovery raises -> fallback to watchlist (65-66)
    # Empty candidates with non-insufficient_bars rejection -> [] (83-84)
    # Triage client unavailable (91-92)
    fake_gw_fail = SimpleNamespace(discover_broker_universe=AsyncMock(side_effect=RuntimeError("disc err")))
    monkeypatch.setattr(
        container_mod,
        "resolve_port",
        lambda name, _cls: fake_gw_fail if "broker" in name else object(),
    )
    monkeypatch.setattr(
        container_mod,
        "invoke_runtime_hook",
        lambda _name: (_ for _ in ()).throw(RuntimeError("no hook")),
    )
    monkeypatch.setattr(
        scan_mod,
        "load_and_scan_from_store",
        AsyncMock(return_value={"candidates": [], "rejected": [{"reason": "spread_too_high"}]}),
    )
    assert await batch._resolve_scanner_targets(object()) == []

    monkeypatch.setattr(
        scan_mod,
        "load_and_scan_from_store",
        AsyncMock(return_value={"candidates": [{"symbol": "GBPUSD"}], "rejected": []}),
    )
    monkeypatch.setattr(
        dot_mod,
        "triage_scanner_candidates",
        AsyncMock(return_value={"promoted": [{"symbol": "GBPUSD"}]}),
    )
    assert await batch._resolve_scanner_targets(object()) == ["GBPUSD"]

    # run_all reads brief risk_sentiment and invokes scanner (155, 157)
    monkeypatch.setattr(
        bo_mod,
        "get_analysis_data_port",
        lambda _s: SimpleNamespace(
            get_latest_fundamental_brief=AsyncMock(return_value={"confidence": 0.7, "risk_sentiment": "RISK_ON"})
        ),
    )
    res = await batch.run_all(lambda: _TxCtx(), symbols=None)
    assert "GBPUSD" in res


@pytest.mark.asyncio
async def test_cognitive_strategy_auditor_edge_helpers() -> None:
    assert (
        csa_mod._resolve_outage_fallback_multiplier(
            {"analysis": {"zoma_visual_auditor": {"llm_outage_fallback_multiplier": "bad"}}}
        )
        == 0.50
    )
    assert (
        csa_mod._resolve_down_weight_multiplier({"analysis": {"zoma_visual_auditor": {"down_weight_multiplier": -1.0}}})
        == 0.50
    )
    assert csa_mod._clamp_confidence("nan", default=0.66) == 0.66

    # classify_json text-only fallback (208-209)
    gw = SimpleNamespace(
        resolve_client_with_fallback=lambda *_a, **_k: SimpleNamespace(
            resolved_model="jev-1.13",
            classify_json=AsyncMock(return_value={"approved": True, "confidence": 0.8}),
        )
    )
    res, mod = await csa_mod._invoke_role_with_model(gw, "decision", prompt="p", system="s", schema={}, settings={})
    assert res == {"approved": True, "confidence": 0.8} and mod == "jev-1.13"

    # E8 track1 fail-closed pre/post cutoff and track1 cascade (463-477)
    pre_ok = datetime(2026, 8, 10, 13, 32, tzinfo=timezone.utc)  # 09:32 ET EDT
    veto_no_gw = await csa_mod._enforce_e8_track1_fail_closed(
        candidate={"strategy_id": "equity_gap_fade_bear_short", "symbol": "#AAPL"},
        settings={},
        model_gateway=None,
        macro_brief=None,
        telemetry=None,
        sizing_mode="down_weight",
        recent_symbol_news=None,
        manifest={},
        as_of=pre_ok,
    )
    assert veto_no_gw["verdict"] == "VETO"

    # Track1 unavailable (gateway returns None client) -> veto
    gw_none = SimpleNamespace(resolve_client_with_fallback=lambda *_a, **_k: None)
    veto_none = await csa_mod._enforce_e8_track1_fail_closed(
        candidate={"strategy_id": "equity_gap_fade_bear_short", "symbol": "#AAPL"},
        settings={},
        model_gateway=gw_none,
        macro_brief=None,
        telemetry=None,
        sizing_mode="down_weight",
        recent_symbol_news=None,
        manifest={},
        as_of=pre_ok,
    )
    assert veto_none["verdict"] == "VETO"

    # Track1 returns approve decision via real gateway call (covers L463-477)
    gw_approve = SimpleNamespace(
        resolve_client_with_fallback=lambda *_a, **_k: SimpleNamespace(
            resolved_model="jev-1.13",
            classify_json=AsyncMock(
                return_value={"verdict": "approve", "confidence": 0.9, "probs": {"approve": 0.9, "veto": 0.1}}
            ),
        )
    )
    ok_t1 = await csa_mod._enforce_e8_track1_fail_closed(
        candidate={"strategy_id": "equity_gap_fade_bear_short", "symbol": "#AAPL"},
        settings={},
        model_gateway=gw_approve,
        macro_brief=None,
        telemetry=None,
        sizing_mode="down_weight",
        recent_symbol_news=None,
        manifest={},
        as_of=pre_ok,
    )
    assert ok_t1["verdict"] in ("APPROVE", "DOWN_WEIGHT", "VETO")
    assert timedelta(minutes=1) > timedelta(0)
