"""Wave 15G tests closing exact residual gaps in _analysis_preflight_sizing.py."""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from monika.application.execution.service.executors import _analysis_preflight_sizing as aps_mod


@asynccontextmanager
async def _lock_ok(*_a: object, **_k: object):
    yield True


@pytest.mark.asyncio
async def test_preflight_sizing_non_equity_slot_decay_and_metals_multiplier(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Covers _analysis_preflight_sizing.py: 456 (non-equity open_grp_count += len),
    # 484->491 (slot_decay_mult set / has_legacy_s1 False), 488 (metals inside list), 489->491 (non-metals)
    from monika.application.execution.service import order_executor as oe_mod

    monkeypatch.setattr(oe_mod, "transactional_advisory_lock", _lock_ok)
    now = datetime(2026, 8, 10, 12, 0, tzinfo=timezone.utc)
    seen_kwargs: list[dict[str, object]] = []

    async def _calc_sizing(**kw: object) -> object:
        seen_kwargs.append(dict(kw))
        return SimpleNamespace(is_valid=False, rejection_reasons=["stop"], recommended_lots=0.0)

    order_store = SimpleNamespace(
        get_latest_vix_close=AsyncMock(return_value=18.0),
        list_open_strategy_symbols=AsyncMock(return_value=["US500"]),
    )

    def _make_svc(risk_cfg: dict[str, object]) -> object:
        return SimpleNamespace(
            settings={"paper_trading": {"enabled": True, "initial_balance": 10000.0}, "trading": {"risk": risk_cfg}},
            dry_run=True,
            _get_current_price=AsyncMock(return_value=(1.1000, False, 1.0)),
            sizer=SimpleNamespace(calculate_with_session=AsyncMock(side_effect=_calc_sizing)),
            gate=SimpleNamespace(check=AsyncMock(), evaluate_proposal=AsyncMock()),
            mt5=SimpleNamespace(get_symbol_info=AsyncMock(return_value=None)),
            _log_result=AsyncMock(),
        )

    def _make_ana(strat_id: str, sym: str) -> object:
        return SimpleNamespace(
            id=1,
            symbol=sym,
            decision="buy",
            entry_zone={},
            stop_loss=1.0900,
            take_profit=1.1200,
            source_strategy_id=strat_id,
            decision_source="quant",
            _trade_meta={},
        )

    # Case 1: index_ibs_pullback with group_slot_decay_weights -> hits 456 (non-equity count) and 484->491
    await aps_mod.run_preflight_entry_and_sizing(
        _make_svc({"group_slot_decay_weights": [1.0, 0.5]}),
        session=SimpleNamespace(),
        analysis=_make_ana("index_ibs_pullback", "US500"),
        start=now,
        symbol="US500",
        decision="buy",
        account_equity=10000.0,
        order_store=order_store,
    )
    # Case 2: metals_donchian_trend with no slot_decay weights -> hits 488 (elif is_metals_quant)
    await aps_mod.run_preflight_entry_and_sizing(
        _make_svc({"metals_risk_multiplier": 0.75}),
        session=SimpleNamespace(),
        analysis=_make_ana("metals_donchian_trend", "XAUUSD"),
        start=now,
        symbol="XAUUSD",
        decision="buy",
        account_equity=10000.0,
        order_store=order_store,
    )
    # Case 3: connors_rsi2_equity with slot_decay_multiplier already in _trade_meta -> hits 489->491 (skip elif)
    ana3 = _make_ana("connors_rsi2_equity", "AAPL.US")
    ana3._trade_meta = {"slot_decay_multiplier": 0.9}
    await aps_mod.run_preflight_entry_and_sizing(
        _make_svc({}),
        session=SimpleNamespace(),
        analysis=ana3,
        start=now,
        symbol="AAPL.US",
        decision="buy",
        account_equity=10000.0,
        order_store=order_store,
    )
    assert len(seen_kwargs) == 3
    assert seen_kwargs[1].get("slot_decay_multiplier") == 0.75
    assert seen_kwargs[2].get("slot_decay_multiplier") == 0.9
