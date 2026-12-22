"""Unit tests closing remaining gaps in _paper_d1_atr_exit."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from monika.application.analytics import _paper_d1_atr_exit as pda


@pytest.mark.asyncio
async def test_paper_d1_atr_exit_all_remaining_branches() -> None:
    fri = datetime(2026, 8, 7, 14, 0, tzinfo=timezone.utc)
    wed = datetime(2026, 8, 12, 14, 0, tzinfo=timezone.utc)
    assert pda._count_nyse_days(wed, fri) == 0
    assert pda._count_nyse_days(fri, wed) == 3

    async def _fin(ts, px, reason):
        return {"ts": ts, "px": px, "reason": reason}

    # Sell side SL hit
    bars_sl = [SimpleNamespace(timestamp=fri + timedelta(days=1), open=100.0, high=112.0, low=99.0, close=105.0)]
    res_sl, _ = await pda.apply_d1_atr_trail_paper_exit(
        evaluator=SimpleNamespace(_bars_since_open=AsyncMock(return_value=bars_sl)),
        session=None,
        trade=SimpleNamespace(direction="sell", opened_at=fri, stop_loss=110.0, take_profit=90.0),
        override_cfg={"trail_mult": 1.0},
        now=wed + timedelta(days=5),
        spread=0.5,
        trail_fn=lambda _t, _sl: True,
        finalize_bar_close=_fin,
    )
    assert res_sl is not None and res_sl["reason"] == "sl_hit"

    # Buy side TP hit
    bars_tp = [SimpleNamespace(timestamp=fri + timedelta(days=1), open=100.0, high=120.0, low=99.0, close=115.0)]
    res_tp, _ = await pda.apply_d1_atr_trail_paper_exit(
        evaluator=SimpleNamespace(_bars_since_open=AsyncMock(return_value=bars_tp)),
        session=None,
        trade=SimpleNamespace(direction="buy", opened_at=fri, stop_loss=90.0, take_profit=115.0),
        override_cfg={"trail_mult": 1.0},
        now=wed + timedelta(days=5),
        spread=0.0,
        trail_fn=lambda _t, _sl: True,
        finalize_bar_close=_fin,
    )
    assert res_tp is not None and res_tp["reason"] == "tp_hit"

    # max_hold_trading_days expiry
    bars_hold = [
        SimpleNamespace(timestamp=fri + timedelta(days=i), open=100.0, high=102.0, low=99.0, close=101.0)
        for i in range(1, 6)
    ]
    res_hd, _ = await pda.apply_d1_atr_trail_paper_exit(
        evaluator=SimpleNamespace(_bars_since_open=AsyncMock(return_value=bars_hold)),
        session=None,
        trade=SimpleNamespace(direction="buy", opened_at=fri, stop_loss=80.0, take_profit=150.0),
        override_cfg={"max_hold_trading_days": 2, "trail_mult": 5.0},
        now=wed + timedelta(days=5),
        spread=0.0,
        trail_fn=lambda _t, _sl: False,
        finalize_bar_close=_fin,
    )
    assert res_hd is not None and res_hd["reason"] == "d1_atr_trail_max_hold"

    # Sell side trailing SL tightened, trail_fn returns False -> sl_modified stays False
    bars_tr = [
        SimpleNamespace(
            timestamp=fri + timedelta(days=i), open=100.0 - i, high=101.0 - i, low=99.0 - i, close=100.0 - i
        )
        for i in range(1, 5)
    ]
    res_tr, mod_tr = await pda.apply_d1_atr_trail_paper_exit(
        evaluator=SimpleNamespace(_bars_since_open=AsyncMock(return_value=bars_tr)),
        session=None,
        trade=SimpleNamespace(direction="sell", opened_at=fri, stop_loss=120.0, take_profit=50.0),
        override_cfg={"trail_mult": 1.0},
        now=wed + timedelta(days=10),
        spread=0.0,
        trail_fn=lambda _t, _sl: False,
        finalize_bar_close=_fin,
    )
    assert res_tr is None and mod_tr is False
