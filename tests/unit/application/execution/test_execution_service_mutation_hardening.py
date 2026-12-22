# ==============================================================================
# File: tests/unit/application/execution/test_execution_service_mutation_hardening.py
# Description: Outcome-asserting mutation hardening tests for ExecutionService
# ==============================================================================

from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest

from monika.application.execution.broker_registry import BrokerAdapterRegistry
from monika.application.execution.execution_service import ExecutionService, RateThrottler


class _RecordingGateway:
    def __init__(self, *, is_live: bool = False) -> None:
        self.idempotency = object()
        self.is_live = is_live
        self.live_broker_calls: list[dict[str, Any]] = []
        self.throttler_calls: list[dict[str, Any]] = []
        self.terminal_calls: list[dict[str, Any]] = []
        self.is_live_calls: list[Any] = []

    def is_live_terminal_broker(self, broker: Any) -> bool:
        self.is_live_calls.append(broker)
        return self.is_live

    def create_terminal_client(self, settings: dict[str, Any]) -> Any:
        marker = SimpleNamespace(kind="terminal", settings=settings)
        self.terminal_calls.append(settings)
        return marker

    def create_live_broker(self, mt5: Any, *, settings: dict[str, Any], dry_run: bool, service: Any) -> Any:
        self.live_broker_calls.append({"mt5": mt5, "settings": settings, "dry_run": dry_run, "service": service})
        return SimpleNamespace(kind="live_broker")

    def create_rate_throttler(self, settings: dict[str, Any]) -> Any:
        self.throttler_calls.append(settings)
        return SimpleNamespace(kind="throttler", settings=settings)


def test_rate_throttler_passes_empty_dict_when_settings_none() -> None:
    """RateThrottler forwards {} when settings is None and exact dict when supplied."""
    gw = _RecordingGateway()
    with patch("monika.application.execution.execution_service.resolve_port", return_value=gw):
        t_none = RateThrottler(None)
        t_cfg = RateThrottler({"max_orders_per_min": 5})
    assert t_none.settings == {}
    assert t_cfg.settings == {"max_orders_per_min": 5}


def test_execution_service_init_defaults_di_and_adapter_keys() -> None:
    """Verify dry_run default, gateway/lock/verifier/throttler wiring, and live/mt5/mt5_live bypass."""
    gw = _RecordingGateway()
    settings = {"paper_trading": {"enabled": False}, "trading": {"risk": {"max_risk_percent": 1.0}}}
    sentinel_sizer = SimpleNamespace(kind="sizer")
    sentinel_gate = SimpleNamespace(kind="gate")

    with (
        patch(
            "monika.application.execution.execution_service.resolve_shared_position_sizer",
            return_value=sentinel_sizer,
        ) as mock_sizer,
        patch(
            "monika.application.execution.execution_service.resolve_shared_risk_gate",
            return_value=sentinel_gate,
        ) as mock_gate,
    ):
        svc = ExecutionService(settings=settings, broker_gateway=gw)

    assert svc._broker_gateway is gw
    assert svc.dry_run is False
    assert isinstance(svc._execution_lock, asyncio.Lock)
    assert svc.evidence_verifier.settings is settings
    assert svc.rate_throttler.kind == "throttler"
    assert svc.rate_throttler.settings is settings
    assert svc.idempotency_guard is gw.idempotency
    assert svc.sizer is sentinel_sizer
    assert svc.gate is sentinel_gate
    mock_sizer.assert_called_once_with(settings=settings, mt5_client=svc.mt5)
    mock_gate.assert_called_once_with(settings=settings, mt5_client=svc.mt5)
    assert len(gw.live_broker_calls) == 1
    assert gw.live_broker_calls[0]["mt5"] is svc.mt5
    assert gw.live_broker_calls[0]["dry_run"] is False
    assert gw.live_broker_calls[0]["service"] is svc

    # Explicit live/mt5/mt5_live adapter keys (and empty default) must bypass BrokerAdapterRegistry lookup
    BrokerAdapterRegistry.reset()
    try:
        for live_key in ("live", "mt5", "mt5_live"):
            BrokerAdapterRegistry.register(live_key, SimpleNamespace(kind=f"should_not_use_{live_key}"))
            gw_k = _RecordingGateway()
            cfg = {"paper_trading": {"enabled": True}, "execution": {"adapter_type": live_key}}
            svc_k = ExecutionService(settings=cfg, broker_gateway=gw_k)
            assert svc_k.broker_adapter.kind == "live_broker"

        # Empty adapter_key must not trigger BrokerAdapterRegistry.get("")
        with patch.object(BrokerAdapterRegistry, "get") as mock_reg_get:
            gw_empty = _RecordingGateway()
            svc_empty = ExecutionService(settings={"paper_trading": {"enabled": True}}, broker_gateway=gw_empty)
            assert svc_empty.broker_adapter.kind == "live_broker"
        mock_reg_get.assert_not_called()
    finally:
        BrokerAdapterRegistry.reset()

    # Non-terminal chosen_adapter passes exact adapter instance to is_live_terminal_broker
    custom_adapter = SimpleNamespace(kind="custom", mt5_client=SimpleNamespace(kind="embedded_mt5"))
    gw_c = _RecordingGateway(is_live=False)
    svc_c = ExecutionService(
        settings={"paper_trading": {"enabled": True}},
        broker_adapter=custom_adapter,
        broker_gateway=gw_c,
        position_sizer=sentinel_sizer,
        risk_gate=sentinel_gate,
    )
    assert gw_c.is_live_calls == [custom_adapter]
    assert svc_c.mt5 is custom_adapter.mt5_client

    # Non-dict settings must still resolve cleanly with default=""
    gw_nd = _RecordingGateway()
    bad_settings: Any = "invalid_non_dict"
    with (
        patch(
            "monika.application.execution.execution_service.resolve_execution_adapter_type",
            return_value="",
        ) as mock_adapter_type,
        patch("monika.domain.execution.verification_engine.EvidenceFirstVerifier"),
    ):
        ExecutionService(
            settings=bad_settings,
            broker_gateway=gw_nd,
            position_sizer=sentinel_sizer,
            risk_gate=sentinel_gate,
        )
    mock_adapter_type.assert_called_once_with({}, default="")


async def test_execution_service_aclose_guards_and_error_logs(caplog: pytest.LogCaptureFixture) -> None:
    """aclose skips missing hooks cleanly and logs exact debug messages on close/disconnect errors."""
    gw = _RecordingGateway()
    svc = ExecutionService(settings={"paper_trading": {"enabled": True}}, broker_gateway=gw)

    # Neither broker_adapter.aclose nor mt5.disconnect present: zero error logs
    with caplog.at_level(logging.DEBUG, logger="TradingAgent.ExecutionService"):
        await svc.aclose()
    assert not any("Error closing" in r.message or "Error disconnecting" in r.message for r in caplog.records)

    # Async aclose/disconnect invoked and awaited
    events: list[str] = []

    async def _aclose_ok() -> None:
        events.append("broker_closed")

    async def _disconnect_ok() -> None:
        events.append("mt5_disconnected")

    svc.broker_adapter = SimpleNamespace(aclose=_aclose_ok)
    svc.mt5 = SimpleNamespace(disconnect=_disconnect_ok)
    await svc.aclose()
    assert events == ["broker_closed", "mt5_disconnected"]

    # Failing hooks log exact diagnostic messages
    def _boom_close() -> None:
        raise RuntimeError("close_boom")

    def _boom_disc() -> None:
        raise RuntimeError("disc_boom")

    caplog.clear()
    svc.broker_adapter = SimpleNamespace(aclose=_boom_close)
    svc.mt5 = SimpleNamespace(disconnect=_boom_disc)
    with caplog.at_level(logging.DEBUG, logger="TradingAgent.ExecutionService"):
        await svc.aclose()
    assert any("[ExecutionService] Error closing broker_adapter: close_boom" in r.message for r in caplog.records)
    assert any("[ExecutionService] Error disconnecting MT5: disc_boom" in r.message for r in caplog.records)
