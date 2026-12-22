"""Wave 11B tests closing edge coverage gaps in orchestrator/monitors.py."""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from monika.application.orchestrator import monitors as mon_mod


class _DummyMonitorHost(mon_mod.AgentMonitorsMixin):
    def __init__(self) -> None:
        self.settings = {"asset_universe": ["EURUSD"]}
        self.shutdown_event = asyncio.Event()
        self.mt5_client = None
        self.mt5_health_checker = None
        self.execution_service = None
        self.market_data_scheduler = None
        self.event_bus = None
        self._warmup_complete = asyncio.Event()


@pytest.mark.asyncio
async def test_monitors_tick_warmup_and_reconnect(monkeypatch: pytest.MonkeyPatch) -> None:
    host = _DummyMonitorHost()
    host.shutdown_event.set()

    # Warmup abort paths in what-if and micro-playbook loops (194-197, 234-237)
    host._warmup_complete = asyncio.Event()
    from monika.core import container as container_mod

    monkeypatch.setattr(
        container_mod,
        "resolve_port",
        lambda *_a, **_k: SimpleNamespace(open_tx=None, send_critical=AsyncMock(), send_info=AsyncMock()),
    )
    await host._run_whatif_resolver()
    await host._run_micro_playbook_compiler_loop()

    # Tick stream numeric quote_ts + regressed timestamp drop (114, 126-127)
    host.shutdown_event = asyncio.Event()
    now_ts = time.time()
    quotes = iter(
        [
            {"bid": 1.1, "ask": 1.1002, "last": 1.1001, "time": now_ts},
            {"bid": 1.1, "ask": 1.1002, "last": 1.1001, "time": now_ts - 5.0},
        ]
    )

    async def _get_price(_sym: str):
        try:
            return next(quotes)
        except StopIteration:
            host.shutdown_event.set()
            return None

    host.mt5_client = SimpleNamespace(is_connected=AsyncMock(return_value=True), get_current_price=_get_price)
    orig_wait = asyncio.wait_for

    async def _fast_wait(coro, timeout=None):  # noqa: ASYNC109
        coro.close()
        if host.shutdown_event.is_set():
            return True
        raise TimeoutError()

    monkeypatch.setattr(asyncio, "wait_for", _fast_wait)
    await host._run_tick_stream_loop()
    monkeypatch.setattr(asyncio, "wait_for", orig_wait)

    # MT5 health monitor: fail -> reconnect -> reconciliation warning, event bus, bg sync, notify fail
    host.shutdown_event = asyncio.Event()
    calls = {"n": 0}

    async def _wait_seq(coro, timeout=None):
        calls["n"] += 1
        if calls["n"] <= 2:
            coro.close()
            raise TimeoutError()
        host.shutdown_event.set()
        return await coro

    monkeypatch.setattr(asyncio, "wait_for", _wait_seq)
    health_seq = iter([False, True])
    host.mt5_health_checker = SimpleNamespace(
        is_healthy=AsyncMock(side_effect=lambda: next(health_seq)),
        record_failure=lambda: None,
        record_success=lambda: None,
    )
    host.event_bus = SimpleNamespace(publish=AsyncMock())
    host.market_data_scheduler = SimpleNamespace(sync_now=AsyncMock())
    host.execution_service = SimpleNamespace(
        sync_positions=AsyncMock(side_effect=RuntimeError("sync boom")),
        reconcile_inflight_orders=AsyncMock(),
        effect_gate=SimpleNamespace(mark_reconciled=lambda: None),
        broker_adapter=None,
    )
    host.mt5_client = SimpleNamespace(
        ensure_connected=AsyncMock(return_value=False),
        pending_action_manager=SimpleNamespace(
            reconcile_at_boot=AsyncMock(return_value=[{"status": "OK"}]),
            has_ambiguous_actions=lambda: False,
        ),
    )
    fake_notif = SimpleNamespace(
        send_critical=AsyncMock(),
        send_info=AsyncMock(side_effect=RuntimeError("tg fail")),
    )
    monkeypatch.setattr(container_mod, "resolve_port", lambda *_a, **_k: fake_notif)
    await host._run_mt5_health_monitor()
    bg_tasks = list(getattr(host, "_background_tasks", ()))
    if bg_tasks:
        await asyncio.gather(*bg_tasks)
    host.event_bus.publish.assert_awaited_once()
    host.market_data_scheduler.sync_now.assert_awaited_once()
