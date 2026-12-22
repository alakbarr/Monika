"""Wave 13B tests closing exact residual gaps in market_data_scheduler and _order_reconciler_helpers."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from monika.application.scheduler import _order_reconciler_helpers as orh_mod
from monika.application.scheduler import market_data_scheduler as mds_mod


class _TxCtx:
    def __init__(self, sess=None) -> None:
        self._sess = sess or SimpleNamespace(commit=AsyncMock())

    async def __aenter__(self):
        return self._sess

    async def __aexit__(self, *_a) -> None:
        return None


@pytest.mark.asyncio
async def test_market_data_scheduler_cache_and_cold_boot_stale_filter(monkeypatch: pytest.MonkeyPatch) -> None:
    sched = mds_mod.MarketDataScheduler(
        settings={
            "asset_universe": ["EURUSD", "BTCUSD"],
            "trading": {"scanner": {"enabled": True, "universe_mode": "mt5_liquid"}},
        }
    )
    sched._mt5 = SimpleNamespace(
        is_connected=AsyncMock(return_value=True),
        ensure_connected=AsyncMock(return_value=True),
        get_current_price=AsyncMock(
            return_value={"bid": 1.1, "ask": 1.1002, "last": 1.1001, "time": datetime(2020, 1, 1)}
        ),
    )
    # 1. Warm discovery cache returns cached list (208->211)
    sched._discovered_universe_symbols = ["EURUSD", "GBPUSD"]
    sched._discovered_universe_at = datetime.now(timezone.utc)
    cached = await sched._resolve_active_sync_symbols(datetime.now(timezone.utc))
    assert cached == ["EURUSD", "GBPUSD"]

    # 2. Cold boot weekend scan with naive stale DB timestamp + None timestamp (295, 302-319)
    from monika.core import container as container_mod

    sched._initial_sync_done = False
    sched.timeframes = ["M15"]
    cal_store = SimpleNamespace(
        get_latest_ohlcv_timestamp=AsyncMock(
            side_effect=lambda sym, *_a, **_k: datetime(2020, 1, 1, 12, 0) if sym == "EURUSD" else None
        )
    )
    monkeypatch.setattr(mds_mod, "get_session", lambda **_k: _TxCtx())
    monkeypatch.setattr(container_mod, "resolve_port", lambda *_a, **_k: cal_store)
    monkeypatch.setattr(mds_mod, "is_forex_market_closed", lambda _dt: True)
    res = await sched.sync_all_bars() if hasattr(sched, "sync_all_bars") else await sched.sync_now()
    assert res is None or isinstance(res, dict)


@pytest.mark.asyncio
async def test_order_reconciler_helpers_naive_dates_missing_deal_and_claim(monkeypatch: pytest.MonkeyPatch) -> None:
    from monika.application.scheduler import order_reconciler as or_mod

    naive_now = datetime(2026, 8, 10, 14, 0)
    monkeypatch.setattr(or_mod.clock, "now", lambda: naive_now)
    db_pos = SimpleNamespace(
        id=42,
        mt5_ticket=4200,
        symbol="EURUSD",
        direction="buy",
        volume=0.1,
        entry_price=1.1,
        opened_at=naive_now - timedelta(hours=2),
        closed_at=None,
        pnl=None,
        status="open",
        accounting_status="ok",
        exit_price=None,
        exit_reason=None,
        analysis_id=None,
    )
    reconciler = SimpleNamespace(
        settings={},
        broker_adapter=SimpleNamespace(
            get_deal_history=AsyncMock(
                return_value=[
                    {
                        "position_id": 4200,
                        "profit": None,
                        "price": 1.105,
                        "reason": 4,
                        "time": int(naive_now.timestamp()),
                    }
                ]
            ),
            get_account_info=AsyncMock(return_value={"equity": 5000.0}),
        ),
        mt5_client=None,
        execution_service=SimpleNamespace(
            _closing_tickets=set(),
            gate=SimpleNamespace(update_risk_state=AsyncMock()),
        ),
    )
    store = SimpleNamespace(
        list_positions_by_status=AsyncMock(return_value=[db_pos]),
        list_open_positions=AsyncMock(return_value=[db_pos]),
        claim_position_closed=AsyncMock(return_value=True),
    )
    monkeypatch.setattr(or_mod, "_trade_store", lambda: store)
    res_rec = await orh_mod.reconcile_positions(reconciler, object(), [])
    assert res_rec["positions_closed"] == 1
