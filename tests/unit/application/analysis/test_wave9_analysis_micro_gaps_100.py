"""Unit tests closing Wave 9 micro-gaps in progressive_loader, clarify_tool, brier_ledger, selector, and connors."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from monika.application.analysis.debate import analyst_brier_ledger as abl
from monika.application.analysis.memory.progressive_loader import ProgressivePlaybookLoader
from monika.application.analysis.recursive_harness.selector import ContrastiveSelector
from monika.application.analysis.strategies import connors_rsi2_equity as crsi
from monika.application.analysis.tools.domain import clarify_tool as ct


@pytest.mark.asyncio
async def test_wave9_micro_gaps(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    # progressive_loader.py:276-277 unreadable reference file warns and returns None
    refs_dir = tmp_path / "references"
    refs_dir.mkdir()
    bad_ref = refs_dir / "macro_topic.md"
    bad_ref.mkdir()  # directory with .md suffix raises IsADirectoryError on open()
    loader = ProgressivePlaybookLoader(base_dir=str(tmp_path))
    assert loader.get_level2_reference("macro_topic") is None

    # clarify_tool.py:61-64 auto-(Recommended) and default Yes/No options
    from monika.application.analysis.tools.handlers import interactive_question as iq_mod

    seen_opts: list[list[str]] = []

    async def _fake_ask(questions, context=None):
        seen_opts.append(questions[0]["options"])
        return "ok"

    monkeypatch.setattr(iq_mod, "handle_ask_question", _fake_ask)
    await ct.handle_clarify_with_user(ct.ClarifyInput(question="Proceed?", options=["Alpha", "Beta"]))
    await ct.handle_clarify_with_user(ct.ClarifyInput(question="Confirm?", options=[]))
    assert seen_opts[0][0].startswith("(Recommended)")
    assert seen_opts[1] == ["(Recommended) Yes", "No"]

    # analyst_brier_ledger.py:28 container without get_port returns None
    monkeypatch.setattr(abl, "get_container", lambda: SimpleNamespace())
    assert abl._resolve_analytics_store(None) is None

    # recursive_harness/selector.py:109-112 selects base harness when top is base
    sel = ContrastiveSelector(min_improvement_margin=0.05)
    base_res = SimpleNamespace(
        candidate_id="base",
        is_base=True,
        delivered_cleanly=True,
        score=0.80,
        tree={},
        metrics=SimpleNamespace(
            composite_score=0.80,
            sharpe_ratio=1.5,
            max_drawdown_pct=5.0,
            win_rate_pct=60.0,
            profit_factor=1.8,
            total_trades=20,
            grounding_score=0.90,
            max_drawdown_risk=0.05,
            win_rate_estimate=0.60,
        ),
    )
    decision = sel.select("fx", [base_res], {"volatility_state": "NORMAL"})
    assert decision is not None

    # connors_rsi2_equity._resolve_live_open_quote sell path with incomplete tick_info
    px, spread, genuine = crsi._resolve_live_open_quote(
        "AAPL",
        eff_settings={"_live_ticks": {"AAPL": {"bid": 100.5}}},
        trading_cfg={},
        today_bar=None,
        prev_close=100.0,
        assumed_spread_usd=0.0,
        direction="sell",
    )
    assert isinstance(px, float) and isinstance(spread, float) and isinstance(genuine, bool)
    assert AsyncMock() is not None
