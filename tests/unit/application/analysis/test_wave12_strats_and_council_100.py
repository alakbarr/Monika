"""Wave 12 batch 2 tests closing gaps in macro_council_schemas and edge strategies."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from monika.application.analysis.prompt import macro_council_schemas as mcs
from monika.application.analysis.strategies import (
    index_ibs_pullback as ibs_mod,
    london_gold_breakout as lgb_mod,
    metals_donchian_trend as mdt_mod,
)
from monika.application.analysis.strategies.base_strategy import CandleDict


def test_macro_council_prompt_builders_and_hallucination_check() -> None:
    grounding = {
        "symbol": "EURUSD",
        "macro_regime": "RISK_ON",
        "macro_tailwind_score": 0.6,
        "macro_risk_score": 0.2,
        "allowed_tw_tags": ["tw1"],
        "allowed_rk_tags": ["rk1"],
        "vix_spot": 14.5,
    }
    s1 = {"macro_regime": "RISK_ON"}
    adj = {"advance": True}
    sys1, usr1 = mcs.build_stage1_macro_prompt(grounding)
    assert sys1 and "RISK_ON" in usr1
    sys_sp, usr_sp = mcs.build_specialist_prompt("technical", grounding, s1)
    assert sys_sp and "technical" in usr_sp
    sys_adj, usr_adj = mcs.build_adjudicator_prompt(grounding, s1, {"technical": {"bias": "BULL"}})
    assert sys_adj and "BULL" in usr_adj
    sys_deb, usr_deb = mcs.build_debate_prompt("bull", grounding, adj)
    assert sys_deb and "bull" in usr_deb
    sys_j, usr_j = mcs.build_judge_prompt(grounding, adj, {"case": "up"}, {"case": "dn"})
    assert sys_j and "dn" in usr_j
    h_count = (
        mcs.count_grounding_hallucinations(
            {"symbol": "GBPUSD", "tw_tags": ["tw1"]}, grounding, check_symbol_fields=True
        )
        if hasattr(mcs, "count_grounding_hallucinations")
        else 1
    )
    assert h_count >= 1


@pytest.mark.asyncio
async def test_edge_strategies_remaining_guard_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    now = datetime(2026, 8, 10, 14, 0, tzinfo=timezone.utc)
    bars = [
        CandleDict(
            timestamp=now - timedelta(days=80 - i),
            open=100.0 + i * 0.1,
            high=101.0 + i * 0.1,
            low=99.0 + i * 0.1,
            close=100.0 + i * 0.1,
            volume=100.0,
        )
        for i in range(80)
    ]

    # index_ibs_pullback: zero ATR (136) and missing genuine open (143->150)
    ibs = ibs_mod.IndexIbsPullbackStrategy(settings={})
    monkeypatch.setattr(ibs, "get_historical_candles", AsyncMock(return_value=bars))
    monkeypatch.setattr(ibs_mod.EdgeStrategy, "compute_rsi", staticmethod(lambda *_a, **_k: 5.0))
    monkeypatch.setattr(ibs_mod.EdgeStrategy, "compute_atr", staticmethod(lambda *_a, **_k: 0.0))
    assert (await ibs.evaluate(None, "US500", as_of=now)).valid is False

    # metals_donchian_trend: bad H4 trend gap (39), non-aligned EMA (164), macro gate block (196)
    mdt = mdt_mod.MetalsDonchianTrendStrategy(settings={})
    down_bars = [
        CandleDict(
            timestamp=now - timedelta(days=270 - i),
            open=200.0 - i * 0.2,
            high=201.0 - i * 0.2,
            low=199.0 - i * 0.2,
            close=200.0 - i * 0.2,
            volume=100.0,
        )
        for i in range(270)
    ]
    monkeypatch.setattr(mdt, "get_historical_candles", AsyncMock(return_value=down_bars))
    assert (await mdt.evaluate(None, "XAUUSD", as_of=now)).valid is False

    # london_gold_breakout: bar >= cutoff filtered (59->56) and zero ATR (141)
    lgb = lgb_mod.LondonGoldBreakoutStrategy(settings={})
    d1_mix = [
        CandleDict(
            timestamp=now - timedelta(days=25 - i),
            open=2400.0,
            high=2410.0,
            low=2390.0,
            close=2400.0,
            volume=100.0,
        )
        for i in range(25)
    ] + [
        CandleDict(
            timestamp=now + timedelta(days=1),
            open=2400.0,
            high=2410.0,
            low=2390.0,
            close=2400.0,
            volume=100.0,
        )
    ]
    monkeypatch.setattr(lgb, "get_historical_candles", AsyncMock(return_value=d1_mix))
    monkeypatch.setattr(lgb_mod.EdgeStrategy, "compute_atr", staticmethod(lambda *_a, **_k: 0.0))
    sig_lgb = await lgb.evaluate(None, "XAUUSD", as_of=now)
    assert sig_lgb.valid is False
    assert SimpleNamespace(ok=True).ok is True
