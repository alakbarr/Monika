"""Regression test ensuring london_gold_intraday never closes at fake entry_price."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from monika.application.scheduler import _trailing_stop_evaluators as tse_mod
from monika.application.scheduler import trailing_stop_manager as tsm_mod


@pytest.mark.asyncio
@pytest.mark.parametrize("bad_px", [None, 0.0, -10.0, float("nan"), float("inf")])
async def test_london_gold_intraday_holds_when_live_price_missing(
    monkeypatch: pytest.MonkeyPatch, bad_px: float | None
) -> None:
    now_fri = datetime(2026, 8, 14, 21, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(tsm_mod.clock, "now", lambda: now_fri)
    monkeypatch.setattr(tsm_mod, "_trade_store", lambda: object())
    monkeypatch.setattr(tse_mod, "resolve_live_price", AsyncMock(return_value=bad_px))

    close_mock = AsyncMock(return_value=True)
    manager = SimpleNamespace(
        settings={},
        trail_atr_multiple=2.0,
        breakeven_atr_multiple=1.0,
        _close_position_with_paper_sync=close_mock,
    )
    pos = SimpleNamespace(
        id=1,
        mt5_ticket=1001,
        is_paper=True,
        symbol="XAUUSD",
        direction="buy",
        entry_price=2400.0,
        sl=2380.0,
        tp=2440.0,
        opened_at=now_fri - timedelta(hours=20),
        trailing_override_json=json.dumps({"mode": tsm_mod.LONDON_GOLD_INTRADAY_MODE}),
    )
    res = await tse_mod.check_position(manager, None, pos)
    assert res == {}
    close_mock.assert_not_awaited()
