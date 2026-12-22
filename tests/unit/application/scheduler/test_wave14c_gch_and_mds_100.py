"""Wave 14C tests closing exact residual gaps in _graph_cycle_helpers and market_data_scheduler."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from monika.application.scheduler import _graph_cycle_helpers as gch_mod
from monika.application.scheduler import market_data_scheduler as mds_mod
from monika.core.container import ServiceContainer
import monika.core.primitives.clock as clock
from monika.domain.ports.broker_gateway_port import BrokerGatewayPort
from monika.domain.ports.calibration_validation_store_port import CalibrationValidationStorePort
from monika.domain.ports.llm_runtime_port import LlmRuntimePort
from monika.domain.ports.scheduler_cycle_store_port import SchedulerCycleStorePort
from monika.domain.ports.scheduler_market_store_port import SchedulerMarketStorePort


class _DummyTx:
    async def __aenter__(self) -> object:
        return SimpleNamespace(commit=AsyncMock(), rollback=AsyncMock())

    async def __aexit__(self, *_a: object) -> None:
        return None


def _swap_container(container: ServiceContainer, key: str, value: object) -> tuple[bool, object]:
    had = container.has(key)
    prev = container.get(key) if had else None
    container.register_instance(key, value)
    return had, prev


def _restore_container(container: ServiceContainer, key: str, had: bool, prev: object) -> None:
    if had and prev is not None:
        container.register_instance(key, prev)


@pytest.mark.asyncio
async def test_graph_cycle_helpers_quant_timesfm_edges(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers 392-393 (list_open_positions error), 397 (non-dict profile), 406 (empty batch_syms), 461-462 (batch error)
    tuesday = datetime(2026, 6, 16, 12, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(clock, "now", lambda: tuesday)

    container = ServiceContainer.get_instance()
    calls: list[list[str]] = []

    async def _cap_tfm(**kw: object) -> None:
        syms = kw.get("symbols")
        if isinstance(syms, list):
            calls.append(syms)

    fake_store = MagicMock(spec=SchedulerCycleStorePort)
    fake_store.open_tx = lambda read_only=False: _DummyTx()
    fake_store.list_open_positions = AsyncMock(side_effect=RuntimeError("pos boom"))
    fake_store.commit_tx = AsyncMock()

    fake_llm = MagicMock(spec=LlmRuntimePort)
    fake_llm.run_timesfm_universe_forecasts = _cap_tfm

    had_s, prev_s = _swap_container(container, "scheduler_cycle_store", fake_store)
    had_l, prev_l = _swap_container(container, "llm_runtime_port", fake_llm)
    try:
        from monika.application.scheduler import graph_cycle_scheduler as gcs_mod

        monkeypatch.setattr(gcs_mod, "get_session", lambda **_k: _DummyTx())
        sched = SimpleNamespace(
            settings={
                "trading": {
                    "asset_universe": ["EURUSD"],
                    "timesfm": {"schedule_profiles": ["bad-not-dict", {"timeframe": "H1", "horizon_steps": 12}]},
                }
            },
            asset_universe=["EURUSD"],
            _cycle_lock=None,
        )
        res = await gch_mod.refresh_timesfm_for_quant_profile(sched)
        assert res["timesfm_refreshed"] == 1
        assert calls == [["EURUSD"]]

        # Empty target_syms inside _run_quant_profile_timesfm_batch hits line 406
        empty_ref = await gch_mod._run_quant_profile_timesfm_batch(sched, [])
        assert empty_ref == 0

        # Exception inside _run_quant_profile_timesfm_batch hits lines 461-462
        fake_llm_boom = MagicMock(spec=LlmRuntimePort)
        fake_llm_boom.run_timesfm_universe_forecasts = AsyncMock(side_effect=RuntimeError("tfm boom"))
        container.register_instance("llm_runtime_port", fake_llm_boom)
        res_err = await gch_mod.refresh_timesfm_for_quant_profile(sched)
        assert res_err["reason"] == "decision_mode_quant_profile"
        assert res_err["timesfm_refreshed"] == 0
    finally:
        _restore_container(container, "scheduler_cycle_store", had_s, prev_s)
        _restore_container(container, "llm_runtime_port", had_l, prev_l)


@pytest.mark.asyncio
async def test_market_data_scheduler_remaining_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers 208->211 (expired discovered universe cache), 308 (crypto skip in cold-boot loop),
    # 318->306 (non-stale non-crypto), 421 (naive datetime tick), 432 & 434-439 (stale float tick)
    sunday = datetime(2026, 8, 9, 12, 0, tzinfo=timezone.utc)

    class _FrozenDT(datetime):
        @classmethod
        def now(cls, tz=None):
            return sunday if tz is not None else sunday.replace(tzinfo=None)

    monkeypatch.setattr(mds_mod, "datetime", _FrozenDT)
    monkeypatch.setattr(mds_mod, "is_forex_market_closed", lambda _dt: True)
    monkeypatch.setattr(mds_mod, "get_session", lambda **_k: _DummyTx())

    fake_gw = MagicMock(spec=BrokerGatewayPort)
    fake_gw.discover_broker_universe = AsyncMock(return_value=[{"symbol": "BTCUSD"}, {"symbol": "EURUSD"}])

    # Friday 21:00 UTC >= fri_close_utc (20:00 UTC) so EURUSD is fresh (hits 318->306)
    fake_cal = MagicMock(spec=CalibrationValidationStorePort)
    fake_cal.get_latest_ohlcv_timestamp = AsyncMock(return_value=_FrozenDT(2026, 8, 7, 21, 0, tzinfo=timezone.utc))

    fake_mds = MagicMock(spec=SchedulerMarketStorePort)
    fake_mds.safe_expunge_tx = AsyncMock()
    fake_mds.open_tx = lambda read_only=False: _DummyTx()
    fake_mds.open_deferred_tx = lambda: _DummyTx()

    container = ServiceContainer.get_instance()
    had_g, prev_g = _swap_container(container, "broker_gateway_port", fake_gw)
    had_c, prev_c = _swap_container(container, "calibration_validation_store", fake_cal)
    had_m, prev_m = _swap_container(container, "scheduler_market_store", fake_mds)

    published: list[object] = []

    class _FakeBus:
        async def publish(self, evt: object) -> None:
            published.append(evt)

    quotes = {
        "BTCUSD": {"bid": 60000.0, "ask": 60010.0, "last": 60005.0, "time": _FrozenDT(2026, 8, 9, 11, 55)},
        "ETHUSD": {
            "bid": 3000.0,
            "ask": 3001.0,
            "last": 3000.5,
            "time": (sunday - timedelta(days=5)).timestamp(),
        },
    }

    async def _fetch_save_all(_sess: object, symbols: list[str], **_k: object) -> dict[str, int]:
        return {s: 0 for s in symbols}

    fake_mt5 = SimpleNamespace(
        is_connected=AsyncMock(return_value=True),
        ensure_connected=AsyncMock(return_value=True),
        get_current_price=AsyncMock(side_effect=lambda s: quotes.get(s)),
        fetch_and_save_all=_fetch_save_all,
    )

    try:
        sched = mds_mod.MarketDataScheduler(
            settings={
                "trading": {
                    "asset_universe": ["BTCUSD", "ETHUSD", "EURUSD"],
                    "scanner": {"universe_mode": "mt5_liquid"},
                }
            },
            mt5_client=fake_mt5,
            event_bus=_FakeBus(),
        )
        # 208->211: stale discovery cache (>21600s) triggers rediscovery
        sched._discovered_universe_symbols = ["BTCUSD"]
        sched._discovered_universe_at = sunday - timedelta(seconds=30000)
        resolved = await sched._resolve_active_sync_symbols(sunday)
        assert "BTCUSD" in resolved and "EURUSD" in resolved

        # Use non-liquid mode for sync_now so target_symbols = ["BTCUSD", "ETHUSD", "EURUSD"]
        sched.settings = {"trading": {"asset_universe": ["BTCUSD", "ETHUSD", "EURUSD"]}}
        sched.asset_universe = ["BTCUSD", "ETHUSD", "EURUSD"]
        sched.timeframes = ["M15"]
        sched._initial_sync_done = False

        res = await sched.sync_now()
        assert isinstance(res, dict) and res.get("status") != "skipped"
        # Only BTCUSD (fresh naive datetime) published; ETHUSD (5d old float) dropped!
        assert [getattr(e, "symbol", None) for e in published] == ["BTCUSD"]
    finally:
        _restore_container(container, "broker_gateway_port", had_g, prev_g)
        _restore_container(container, "calibration_validation_store", had_c, prev_c)
        _restore_container(container, "scheduler_market_store", had_m, prev_m)
