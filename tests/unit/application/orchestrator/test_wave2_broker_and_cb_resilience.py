"""Wave 2 tests: DST cache fix, feed freshness, EA startup grace, tick guard, reconnect heal, boot CB healing."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from monika.application.agent.monitors import startup_watchdog
from monika.application.orchestrator.agent import TradingAgent
from monika.core.container import ServiceContainer
from monika.infrastructure.brokers.ea_bridge.watchdog import EAWatchdog
from monika.infrastructure.brokers.mt5.broker_time import BrokerTimeResolver


def test_broker_time_dst_cache_stays_warm_and_invalidates_on_cfg_change() -> None:
    BrokerTimeResolver.reset_cache()
    try:
        settings_v2 = {"trading": {"mt5": {"broker_utc_offset_hours": 2.0}}}
        now_ts = datetime.now(timezone.utc).timestamp()
        tick_utc3 = now_ts + 3 * 3600 - 2.0
        resolved = BrokerTimeResolver.resolve_offset_from_ticks([("EURUSD", tick_utc3)], settings=settings_v2)
        assert resolved == 10800
        # Repeated lookup with unchanged settings.yaml MUST stay cached!
        assert BrokerTimeResolver.get_cached_offset_if_fresh(settings=settings_v2) == 10800
        # Changing settings.yaml MUST invalidate cache!
        settings_v3 = {"trading": {"mt5": {"broker_utc_offset_hours": 3.0}}}
        assert BrokerTimeResolver.get_cached_offset_if_fresh(settings=settings_v3) is None
    finally:
        BrokerTimeResolver.reset_cache()


@pytest.mark.asyncio
async def test_verify_data_feed_freshness_market_hours_aware(monkeypatch: pytest.MonkeyPatch) -> None:
    sat_noon = datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc)
    fri_close = datetime(2026, 12, 18, 21, 55, tzinfo=timezone.utc)
    five_days_ago = sat_noon - timedelta(days=5)
    two_hours_ago = sat_noon - timedelta(hours=2)

    quotes = {
        "XAUUSD": {"bid": 2650.0, "ask": 2650.5, "time": fri_close},
        "EURUSD": {"bid": 1.0800, "ask": 1.0802, "time": five_days_ago.timestamp()},
        "BTCUSD": {"bid": 90000.0, "ask": 90010.0, "time": two_hours_ago},
        "USDJPY": {"bid": 155.0, "ask": 155.1, "time": five_days_ago.replace(tzinfo=None)},
    }
    client = SimpleNamespace(get_current_price=AsyncMock(side_effect=lambda s: quotes.get(s)))
    monkeypatch.setattr(startup_watchdog.time, "time", lambda: sat_noon.timestamp())

    # Default market_hours_aware=False rejects Fri close (14h > 600s) and 5d quotes
    res_strict = await startup_watchdog.verify_data_feed_freshness(
        client, ["XAUUSD", "EURUSD", "BTCUSD", "USDJPY"], max_stale_sec=600.0
    )
    assert res_strict == {"XAUUSD": False, "EURUSD": False, "BTCUSD": False, "USDJPY": False}

    # market_hours_aware=True accepts Fri-close forex on Saturday, STILL rejects 5d forex & 2h crypto!
    res_aware = await startup_watchdog.verify_data_feed_freshness(
        client, ["XAUUSD", "EURUSD", "BTCUSD", "USDJPY"], max_stale_sec=600.0, market_hours_aware=True
    )
    assert res_aware == {"XAUUSD": True, "EURUSD": False, "BTCUSD": False, "USDJPY": False}


def test_ea_watchdog_startup_grace_suppresses_trip_but_fails_closed() -> None:
    fake_hb = MagicMock()
    fake_hb.check_ea_alive.return_value = (False, -1)
    fake_hb.last_failure_reason = "EA heartbeat file missing"
    trips: list[str] = []

    wd = EAWatchdog(
        heartbeat_manager=fake_hb,
        on_trip_callback=trips.append,
        startup_grace_seconds=60.0,
    )
    alive, stale = wd.check_now()
    assert alive is False and stale == -1
    assert wd.is_alive is False  # fail-closed!
    assert trips == []  # suppressed during grace!

    # After grace window expires, MUST trip immediately
    wd._started_at -= 120.0
    wd.check_now()
    assert wd.is_alive is False
    assert len(trips) == 1


@pytest.mark.asyncio
async def test_mt5_health_monitor_reconnect_clears_degraded_and_reconciles(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stop = asyncio.Event()
    calls = 0

    async def _flaky_is_connected() -> bool:
        nonlocal calls
        calls += 1
        return calls >= 2

    async def _fake_wait_for(awaitable: object, timeout: float = 0.0) -> None:
        if calls >= 2:
            if hasattr(awaitable, "close"):
                awaitable.close()  # type: ignore[union-attr]
            stop.set()
            return
        if hasattr(awaitable, "close"):
            awaitable.close()  # type: ignore[union-attr]
        raise asyncio.TimeoutError

    eg = SimpleNamespace(mark_reconciled=MagicMock())
    pam = SimpleNamespace(reconcile_at_boot=AsyncMock(return_value=[]), has_ambiguous_actions=lambda: False)
    mt5 = SimpleNamespace(
        is_connected=_flaky_is_connected,
        ensure_connected=AsyncMock(return_value=False),
        pending_action_manager=pam,
    )
    agent = TradingAgent({"environment": "test"}, dry_run=True, container=ServiceContainer())
    agent.shutdown_event = stop
    agent._mt5_degraded = True
    agent.mt5_client = mt5
    agent.execution_service = SimpleNamespace(
        broker_adapter=None,
        mt5=mt5,
        effect_gate=eg,
        sync_positions=AsyncMock(),
        reconcile_inflight_orders=AsyncMock(return_value={"total": 0}),
    )
    agent.market_data_scheduler = SimpleNamespace(sync_now=AsyncMock())

    monkeypatch.setattr(asyncio, "wait_for", _fake_wait_for)
    await agent._run_mt5_health_monitor()

    assert agent._mt5_degraded is False
    agent.execution_service.sync_positions.assert_awaited_once()
    agent.execution_service.reconcile_inflight_orders.assert_awaited_once()
    pam.reconcile_at_boot.assert_awaited_once()
    eg.mark_reconciled.assert_called_once()


@pytest.mark.asyncio
async def test_heal_stale_circuit_breakers_at_boot_all_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    from monika.application.orchestrator import recovery as rec_mod
    from monika.core import container as container_mod

    now = datetime.now(timezone.utc)
    stored: dict[str, SimpleNamespace | None] = {"row": None}
    saved: list[str] = []

    class _FakeCtx:
        async def __aenter__(self) -> object:
            return object()

        async def __aexit__(self, *_a: object) -> None:
            return None

    fake_store = SimpleNamespace(
        open_tx=lambda: _FakeCtx(),
        get_system_config_row=AsyncMock(side_effect=lambda **_kw: stored["row"]),
        upsert_system_config=AsyncMock(side_effect=lambda **kw: saved.append(str(kw["value"]))),
    )
    monkeypatch.setattr(container_mod, "resolve_port", lambda *_a, **_kw: fake_store)
    agent = TradingAgent({"environment": "test"}, dry_run=True, container=ServiceContainer())

    # 1. None / empty / "{}" -> no-op
    for val in (None, "", "   ", "{}"):
        stored["row"] = None if val is None else SimpleNamespace(value=val, updated_at=now)
        assert await agent._heal_stale_circuit_breakers_at_boot() is False

    # 2. Malformed JSON / bad schema / unrecognized string -> preserved (fail-closed)
    for bad in ("{bad-json", json.dumps({"components": []}), "weird_garbage"):
        stored["row"] = SimpleNamespace(value=bad, updated_at=now - timedelta(days=5))
        assert await agent._heal_stale_circuit_breakers_at_boot() is False

    # 3. Expired JSON entry pruned, active entry kept
    mixed = json.dumps(
        {
            "components": {
                "expired": {"expires_at": (now - timedelta(hours=2)).isoformat()},
                "active": {"expires_at": (now + timedelta(hours=2)).isoformat()},
                "bad_exp": {"expires_at": "not-a-date"},
            }
        }
    )
    stored["row"] = SimpleNamespace(value=mixed, updated_at=now)
    assert await agent._heal_stale_circuit_breakers_at_boot() is True
    last_saved = json.loads(saved[-1])
    assert "expired" not in last_saved["components"]
    assert "active" in last_saved["components"]
    assert "bad_exp" in last_saved["components"]

    # 4. Stale (>6h) legacy "true:..." cleared; fresh (<6h) legacy preserved
    stored["row"] = SimpleNamespace(value="true:MT5_EA_Bridge: stale", updated_at=now - timedelta(hours=10))
    assert await agent._heal_stale_circuit_breakers_at_boot() is True
    assert saved[-1] == "{}"

    stored["row"] = SimpleNamespace(value="true", updated_at=now - timedelta(hours=1))
    assert await agent._heal_stale_circuit_breakers_at_boot() is False
    _ = rec_mod
