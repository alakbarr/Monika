"""Wave 14E tests closing exact residual gaps in orchestrator/monitors.py."""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from monika.application.analysis.memory import outcome_linker as ol_mod
from monika.application.analysis.memory import skill_evolution as se_mod
from monika.application.orchestrator import monitors as mon_mod
from monika.application.orchestrator import startup_choreography as sc_mod
from monika.core.container import ServiceContainer
from monika.core.primitives import tick_coalescer as tc_mod
from monika.domain.ports.orchestrator_store_port import OrchestratorStorePort


class _DummyTx:
    async def __aenter__(self) -> object:
        return SimpleNamespace()

    async def __aexit__(self, *_a: object) -> None:
        return None


@pytest.mark.asyncio
async def test_monitors_regressed_quote_warmup_and_reconnect_branches(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Covers 126-127 (regressed quote_ts dropped), 196->199 (whatif warmup True),
    # 236->238 (micro playbook warmup True), 402->404, 404->406, 413->419, 420->424 (reconnect minimal exec_svc)
    container = ServiceContainer.get_instance()
    had_o = container.has("orchestrator_store")
    prev_o = container.get("orchestrator_store") if had_o else None
    fake_orch = MagicMock(spec=OrchestratorStorePort)
    fake_orch.open_tx = lambda read_only=False: _DummyTx()
    container.register_instance("orchestrator_store", fake_orch)

    try:
        # 1) Regressed quote timestamp (126-127)
        now_ts = time.time()
        ts_seq = iter([now_ts, now_ts - 10.0])
        shutdown1 = asyncio.Event()
        calls = {"n": 0}

        async def _get_price(_s: str) -> dict[str, object]:
            calls["n"] += 1
            if calls["n"] >= 2:
                shutdown1.set()
            return {"bid": 1.1, "ask": 1.1002, "last": 1.1001, "time": next(ts_seq)}

        monkeypatch.setattr(
            tc_mod,
            "get_tick_coalescer",
            lambda: SimpleNamespace(should_emit=lambda _s: True),
        )
        m1 = mon_mod.AgentMonitorsComponent.__new__(mon_mod.AgentMonitorsComponent)
        m1.settings = {"trading": {"schedule": {"tick_stream_interval_seconds": 0.01}, "asset_universe": ["EURUSD"]}}
        m1.shutdown_event = shutdown1
        m1.mt5_client = SimpleNamespace(is_connected=AsyncMock(return_value=True), get_current_price=_get_price)
        m1.event_bus = SimpleNamespace(publish=AsyncMock())
        m1.publish_tick = AsyncMock()
        m1.position_state_cache = None

        real_wait_for = asyncio.wait_for

        async def _fast_wait(coro, timeout=None):
            if timeout is not None and timeout >= 0.01:
                coro.close()
                raise asyncio.TimeoutError()
            return await real_wait_for(coro, timeout=timeout)

        monkeypatch.setattr(mon_mod.asyncio, "wait_for", _fast_wait)
        await m1._run_tick_stream_loop()
        assert m1.publish_tick.await_count == 1

        # 2) WhatIf resolver (196->199) and MicroPlaybookCompiler (236->238) warmup True
        shutdown2 = asyncio.Event()
        monkeypatch.setattr(sc_mod, "wait_cancellable_event", AsyncMock(return_value=True))
        monkeypatch.setattr(
            ol_mod.OutcomeLinker,
            "process_paper_whatifs",
            AsyncMock(side_effect=lambda _s: shutdown2.set()),
        )
        m2 = mon_mod.AgentMonitorsComponent.__new__(mon_mod.AgentMonitorsComponent)
        m2.settings = {}
        m2.shutdown_event = shutdown2
        m2._warmup_complete = asyncio.Event()
        await m2._run_whatif_resolver()
        assert shutdown2.is_set() is True

        shutdown3 = asyncio.Event()
        monkeypatch.setattr(
            se_mod.MicroPlaybookCompiler,
            "evaluate_and_compile",
            AsyncMock(side_effect=lambda *_a, **_k: (shutdown3.set(), [])[1]),
        )
        m3 = mon_mod.AgentMonitorsComponent.__new__(mon_mod.AgentMonitorsComponent)
        m3.settings = {}
        m3.shutdown_event = shutdown3
        m3._warmup_complete = asyncio.Event()
        await m3._run_micro_playbook_compiler_loop()
        assert shutdown3.is_set() is True

        # 3) MT5HealthMonitor reconnect with minimal execution_service (402->404, 404->406, 413->419, 420->424)
        shutdown4 = asyncio.Event()
        wait_calls = {"n": 0}

        async def _health_wait(_coro, timeout=None):
            _coro.close()
            wait_calls["n"] += 1
            if wait_calls["n"] <= 2:
                raise asyncio.TimeoutError()
            shutdown4.set()
            return True

        monkeypatch.setattr(mon_mod.asyncio, "wait_for", _health_wait)
        m4 = mon_mod.AgentMonitorsComponent.__new__(mon_mod.AgentMonitorsComponent)
        m4.settings = {}
        m4.shutdown_event = shutdown4
        m4.mt5_health_checker = None
        m4.execution_service = SimpleNamespace()  # no sync_positions, no reconcile_inflight_orders, no effect_gate
        m4.mt5_client = SimpleNamespace(
            is_connected=AsyncMock(side_effect=[False, True]),
            ensure_connected=AsyncMock(side_effect=[True]),
        )
        m4.event_bus = None
        m4._mt5_degraded = True
        await m4._run_mt5_health_monitor()
        assert m4._mt5_degraded is False
    finally:
        if had_o and prev_o is not None:
            container.register_instance("orchestrator_store", prev_o)
