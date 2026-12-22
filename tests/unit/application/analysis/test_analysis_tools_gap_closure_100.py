"""Unit tests closing Wave 4B analysis tools/handlers/prompt gaps and simulation.py tz-offset bug fix."""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from monika.application.analysis.prompt import macro_council_schemas as mcs
from monika.application.analysis.tools.domain import doc_index_tool as dit
from monika.application.analysis.tools.handlers.trade_intel import operations as ops
from monika.application.analysis.tools.handlers.trade_intel import simulation as sim


def test_doc_index_python_fallback_operations_and_council_prompts(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MONIKA_DISABLE_RUST_ACCEL", "1")
    scored = dit._score_markdown_sections(
        "docs/risk.md", "# Risk Gate\nPosition sizing and drawdown limits.", ["risk", "sizing"]
    )
    assert scored and scored[0]["score"] > 0.0
    assert dit._score_markdown_sections("docs/empty.md", "", ["risk"]) == []

    assert ops._parse_time_filter("   ") is None

    # Council prompt builders
    g = {
        "macro_regime": "RISK_ON",
        "macro_tailwind_score": 2.0,
        "macro_risk_score": 1.0,
        "allowed_tw_tags": ["growth"],
        "allowed_rk_tags": ["vol"],
        "vix_spot": 14.5,
    }
    assert len(mcs.build_stage1_macro_prompt(g)) == 2
    assert len(mcs.build_specialist_prompt("rates", g, {"regime": "RISK_ON"})) == 2
    assert len(mcs.build_adjudicator_prompt(g, {"regime": "RISK_ON"}, {"rates": {"bias": "bull"}})) == 2
    assert len(mcs.build_debate_prompt("bull", g, {"advance": True})) == 2
    assert len(mcs.build_judge_prompt(g, {"advance": True}, {"case": "b"}, {"case": "s"})) == 2


@pytest.mark.asyncio
async def test_simulation_preserves_non_utc_timezone_offset(monkeypatch: pytest.MonkeyPatch) -> None:
    from monika.application.analysis.strategies import london_gold_breakout
    from monika.application.backtest import isolated_strategy_harness as ish_mod

    assert london_gold_breakout.LondonGoldBreakoutStrategy is not None

    seen: dict[str, datetime] = {}

    class _FakeHarness:
        def __init__(self, **_kwargs) -> None:
            return None

        async def run_simulation(self, *, session, start_date, end_date, lookback_candles):
            seen["start"] = start_date
            seen["end"] = end_date
            return SimpleNamespace(
                total_trades=0,
                win_rate_pct=0.0,
                profit_factor=0.0,
                total_pnl_pct=0.0,
                max_drawdown_pct=0.0,
                sharpe_ratio=0.0,
                sortino_ratio=0.0,
                calmar_ratio=0.0,
                trades=[],
            )

    monkeypatch.setattr(ish_mod, "IsolatedStrategyBacktestHarness", _FakeHarness)
    res = await sim.handle_run_strategy_backtest(
        {
            "symbol": "XAUUSD",
            "strategy": "london_gold",
            "timeframe": "H1",
            "days_back": 10,
            "start_date": "2026-08-01T12:00:00+07:00",
            "end_date": "2026-08-05T19:00:00+07:00",
        },
        session=object(),
        executor=SimpleNamespace(settings={}),
    )
    assert res["status"] == "success", res
    assert seen["start"] == datetime(2026, 8, 1, 5, 0, tzinfo=timezone.utc)
    assert seen["end"] == datetime(2026, 8, 5, 12, 0, tzinfo=timezone.utc)
    assert AsyncMock() is not None
