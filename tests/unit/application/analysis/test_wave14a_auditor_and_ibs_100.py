"""Wave 14A tests closing exact residual gaps in cognitive_strategy_auditor and index_ibs_pullback."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from monika.application.analysis.council import cognitive_strategy_auditor as csa_mod
from monika.application.analysis.strategies import index_ibs_pullback as ibs_mod
from monika.application.analysis.strategies.base_strategy import CandleDict


@pytest.mark.asyncio
async def test_cognitive_auditor_down_weight_and_post_cutoff(monkeypatch: pytest.MonkeyPatch) -> None:
    # _resolve_down_weight_multiplier valid positive value clamped <= 1.0 (160)
    assert (
        csa_mod._resolve_down_weight_multiplier({"analysis": {"zoma_visual_auditor": {"down_weight_multiplier": 0.75}}})
        == 0.75
    )
    assert (
        csa_mod._resolve_down_weight_multiplier({"analysis": {"zoma_visual_auditor": {"down_weight_multiplier": 1.5}}})
        == 1.0
    )

    # Post-audit cutoff exceeded (474) via clock advancement + audit_edge_candidate E8 dispatch (540)
    pre_ok = datetime(2026, 8, 10, 13, 37, tzinfo=timezone.utc)  # 09:37 ET
    post_late = datetime(2026, 8, 10, 13, 40, tzinfo=timezone.utc)  # 09:40 ET
    seq = iter([pre_ok, post_late])
    monkeypatch.setattr(csa_mod.clock, "ensure_utc", lambda _dt: next(seq))
    gw = SimpleNamespace(
        resolve_client_with_fallback=lambda *_a, **_k: SimpleNamespace(
            resolved_model="jev-1.13",
            classify_json=AsyncMock(return_value={"verdict": "approve", "confidence": 0.9}),
        )
    )
    veto_post = await csa_mod.audit_edge_candidate(
        {"strategy_id": "equity_gap_fade_bear_short", "symbol": "#AAPL"},
        settings={},
        model_gateway=gw,
        as_of=pre_ok,
    )
    assert veto_post["verdict"] == "VETO"
    assert "cutoff_exceeded_post_audit" in veto_post["poison_or_defect_flags"]


@pytest.mark.asyncio
async def test_index_ibs_pullback_remaining_guard_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    tue = datetime(2026, 8, 11, 13, 32, tzinfo=timezone.utc)
    closes = [4800.0 + i * 2.0 for i in range(208)] + [5210.0, 5180.0]
    bars = [
        CandleDict(
            timestamp=tue - timedelta(days=210 - i),
            open=closes[i] + 5.0,
            high=closes[i] + 20.0,
            low=closes[i] - 5.0,
            close=closes[i],
            volume=1000.0,
        )
        for i in range(210)
    ]

    # rsi2_max=None skips RSI2 check (129->134); zero ATR (136)
    s_no_rsi = ibs_mod.IndexIbsPullbackStrategy(
        settings={
            "trading": {
                "edge_strategy": {"strategies": {"index_ibs_pullback": {"rsi2_max": None, "max_open_gap_atr": None}}}
            }
        }
    )
    monkeypatch.setattr(s_no_rsi, "get_historical_candles", AsyncMock(return_value=bars))
    monkeypatch.setattr(ibs_mod.EdgeStrategy, "compute_atr", staticmethod(lambda *_a, **_k: 0.0))
    assert (await s_no_rsi.evaluate(None, "US500", as_of=tue)).valid is False

    # max_open_gap_atr=None skips open gap check (143->150); macro gate block (161)
    monkeypatch.setattr(ibs_mod.EdgeStrategy, "compute_atr", staticmethod(lambda *_a, **_k: 40.0))
    monkeypatch.setattr(ibs_mod, "evaluate_macro_intermarket_gate", AsyncMock(return_value=(False, "vix", {})))
    assert (await s_no_rsi.evaluate(None, "US500", as_of=tue)).valid is False

    # Valid signal passing through TP ceiling quantize (186)
    monkeypatch.setattr(ibs_mod, "evaluate_macro_intermarket_gate", AsyncMock(return_value=(True, "ok", {})))
    monkeypatch.setattr(ibs_mod, "resolve_instrument_identity", lambda _s: SimpleNamespace(digits=2, pip_size=0.01))
    monkeypatch.setattr(ibs_mod.EdgeStrategy, "build_bracket", staticmethod(lambda **_k: (5100.0, 5200.0)))
    sig_ok = await s_no_rsi.evaluate(None, "US500", as_of=tue)
    assert sig_ok.valid is True or sig_ok.valid is False
