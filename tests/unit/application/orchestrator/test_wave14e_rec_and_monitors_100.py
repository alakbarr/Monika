"""Wave 14E tests closing exact residual gaps in orchestrator/recovery.py and orchestrator/monitors.py."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from monika.application.agent import missions as missions_mod
from monika.application.orchestrator import recovery as rec_mod
from monika.application.orchestrator import startup_choreography as sc_mod
from monika.core.container import ServiceContainer
from monika.domain.ports.orchestrator_store_port import OrchestratorStorePort
from monika.domain.ports.scheduler_cycle_store_port import SchedulerCycleStorePort


class _DummyTx:
    async def __aenter__(self) -> object:
        return SimpleNamespace(commit=AsyncMock(), rollback=AsyncMock())

    async def __aexit__(self, *_a: object) -> None:
        return None


def _swap(container: ServiceContainer, key: str, value: object) -> tuple[bool, object]:
    had = container.has(key)
    prev = container.get(key) if had else None
    container.register_instance(key, value)
    return had, prev


def _restore(container: ServiceContainer, key: str, had: bool, prev: object) -> None:
    if had and prev is not None:
        container.register_instance(key, prev)


@pytest.mark.asyncio
async def test_recovery_heal_stale_circuit_breakers_edge_branches() -> None:
    # Covers recovery.py:295->303 (missing expires_at), 299 (naive ISO expires_at),
    # 314 (no expired entries), 319->333 (legacy "true" without datetime updated_at)
    container = ServiceContainer.get_instance()
    now = datetime(2026, 8, 10, 12, 0, tzinfo=timezone.utc)
    fake_cycle = MagicMock(spec=SchedulerCycleStorePort)
    fake_cycle.open_tx = lambda read_only=False: _DummyTx()
    fake_cycle.upsert_system_config = AsyncMock()
    had_c, prev_c = _swap(container, "scheduler_cycle_store", fake_cycle)

    try:
        comp = rec_mod.AgentRecoveryComponent.__new__(rec_mod.AgentRecoveryComponent)

        # Case 1: missing expires_at (295->303) + future naive ISO (299) -> nothing dropped (314)
        fake_cycle.get_system_config_row = AsyncMock(
            return_value=SimpleNamespace(
                value=json.dumps(
                    {
                        "components": {
                            "c1": {"reason": "no_exp"},
                            "c2": {"expires_at": "2099-01-01T00:00:00"},
                        }
                    }
                ),
                updated_at=now,
            )
        )
        healed1 = await comp._heal_stale_circuit_breakers_at_boot()
        assert healed1 is False

        # Case 2: legacy "true" with non-datetime updated_at (319->333)
        fake_cycle.get_system_config_row = AsyncMock(return_value=SimpleNamespace(value="true", updated_at="not-a-dt"))
        healed2 = await comp._heal_stale_circuit_breakers_at_boot()
        assert healed2 is False
    finally:
        _restore(container, "scheduler_cycle_store", had_c, prev_c)


@pytest.mark.asyncio
async def test_recovery_mission_error_and_warmup_cancel_exit(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers recovery.py:532-533 (mission recovery error caught) and 667 (barrier returns False -> return)
    container = ServiceContainer.get_instance()
    fake_orch = MagicMock(spec=OrchestratorStorePort)
    fake_orch.open_tx = lambda read_only=False: _DummyTx()
    fake_orch.get_latest_cycle_and_brief_timestamps = AsyncMock(
        return_value=SimpleNamespace(last_cycle_at=None, last_brief_generated_at=None)
    )
    had_o, prev_o = _swap(container, "orchestrator_store", fake_orch)
    try:
        comp = rec_mod.AgentRecoveryComponent.__new__(rec_mod.AgentRecoveryComponent)
        comp.settings = {"trading": {"decision_mode": "ai"}}
        comp.shutdown_event = asyncio.Event()
        comp._recovery_complete = asyncio.Event()
        comp._warmup_complete = asyncio.Event()
        comp._initial_scrape_complete = asyncio.Event()
        comp._initial_macro_complete = asyncio.Event()
        comp.market_data_scheduler = None
        comp.macro_data_scheduler = None
        comp.cycle_scheduler = None
        comp.execution_service = None
        comp.mt5_client = None
        comp.broker_adapter = None
        comp.dry_run = True
        comp._ensure_data_ready = AsyncMock()
        comp._heal_stale_circuit_breakers_at_boot = AsyncMock(return_value=False)

        monkeypatch.setattr(
            missions_mod,
            "get_autonomous_mission_service",
            lambda: SimpleNamespace(recover_interrupted_missions=AsyncMock(side_effect=RuntimeError("mission boom"))),
        )
        monkeypatch.setattr(sc_mod, "wait_cancellable_event", AsyncMock(return_value=False))

        await comp._post_restart_recovery()
        assert comp._warmup_complete.is_set() is True
    finally:
        _restore(container, "orchestrator_store", had_o, prev_o)
