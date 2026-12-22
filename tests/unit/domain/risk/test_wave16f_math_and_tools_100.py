"""Wave 16F tests closing exact residual gaps in position_math, user_chart_review_tools, and paper_tracker."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from monika.application.analysis.tools.handlers import user_chart_review_tools as ucrt_mod
from monika.application.analytics import paper_tracker as pt_mod
from monika.domain.risk import position_math as pm_mod


def test_position_math_overflow_float_and_decimal_quantize_branches() -> None:
    # Covers position_math.py: 271->273 (non-finite profit sum),
    # 340->345 (non-finite pnl_pct * balance), 370-371 (DecimalException on quantize)
    prof, _px, _rsn = pm_mod.summarize_mt5_close_deals([{"profit": 1e308}, {"profit": 1e308}])
    assert prof is None

    usd1 = pm_mod.compute_paper_position_pnl_usd(
        pnl_pct=1e300,
        initial_balance=1e20,
        direction="buy",
        entry_price=None,
        exit_price=None,
        volume=None,
        pip_size=None,
        pip_value_per_lot=None,
    )
    assert usd1 is None

    usd2 = pm_mod.compute_paper_position_pnl_usd(
        pnl_pct=None,
        initial_balance=None,
        direction="buy",
        entry_price=1.0,
        exit_price=1e300,
        volume=1e50,
        pip_size=1e-100,
        pip_value_per_lot=1e50,
    )
    assert usd2 is None


@pytest.mark.asyncio
async def test_user_chart_review_tools_update_and_delete_missing_drawing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Covers user_chart_review_tools.py: 318 (update missing), 330 (delete missing)
    from monika.application.services import terminal_workspace_service as tws_mod

    monkeypatch.setattr(tws_mod.TerminalWorkspaceService, "update_drawing", AsyncMock(return_value=None))
    monkeypatch.setattr(tws_mod.TerminalWorkspaceService, "delete_drawing", AsyncMock(return_value=False))

    r_upd = await ucrt_mod.handle_manage_chart_drawings(
        {"action": "update", "symbol": "EURUSD", "drawing_id": "missing-1"},
        session=SimpleNamespace(),
    )
    assert r_upd["status"] == "error" and "not found" in r_upd["error"].lower()

    r_del = await ucrt_mod.handle_manage_chart_drawings(
        {"action": "delete", "symbol": "EURUSD", "drawing_id": "missing-2"},
        session=SimpleNamespace(),
    )
    assert r_del["status"] == "error" and "not found" in r_del["error"].lower()


@pytest.mark.asyncio
async def test_paper_tracker_calendar_days_and_london_gold_tfs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Covers paper_tracker.py: 259 (max_hold_calendar_days), 309 (LONDON_GOLD_INTRADAY_MODE tfs)
    import json

    now = datetime(2026, 8, 10, 12, 0, tzinfo=timezone.utc)
    t1 = SimpleNamespace(
        id=1,
        symbol="EURUSD",
        direction="buy",
        entry_price=1.1,
        stop_loss=1.09,
        take_profit=1.12,
        opened_at=now - timedelta(hours=1),
        status="open",
        trailing_override_json=json.dumps({"max_hold_calendar_days": 10}),
        source_strategy_id="s1",
    )
    t2 = SimpleNamespace(
        id=2,
        symbol="XAUUSD",
        direction="buy",
        entry_price=2400.0,
        stop_loss=2390.0,
        take_profit=2420.0,
        opened_at=now - timedelta(hours=1),
        status="open",
        trailing_override_json=json.dumps({"mode": pt_mod.LONDON_GOLD_INTRADAY_MODE}),
        source_strategy_id="london_gold_breakout",
    )

    tracker = pt_mod.PaperTracker(settings={})
    tracker._apply_custom_mode_paper_bar_exit = AsyncMock(return_value=(None, False))
    seen_tfs: list[str] = []

    async def _get_bars(_s: object, tr: object, tf: str) -> list[object]:
        if tr.id == 2:
            seen_tfs.append(tf)
        return []

    tracker._get_bars_since_open = _get_bars

    class _Sess:
        async def execute(self, *_a: object, **_k: object) -> object:
            return SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: [t1, t2]))

    monkeypatch.setattr(pt_mod, "clock", SimpleNamespace(now=lambda: now))
    await tracker.check_and_close_trades(_Sess())
    assert seen_tfs == ["M15", "H1"]
