"""Unit tests verifying ExecutionService non-terminal adapter wiring without spawning local MT5."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

from monika.application.execution.broker_registry import BrokerAdapterRegistry
from monika.application.execution.execution_service import ExecutionService
from monika.infrastructure.brokers.mt5_remote_gateway_adapter import MT5RemoteGatewayAdapter
from monika.infrastructure.brokers.simulated_broker_adapter import SimulatedBrokerAdapter


class _WrappedSimulatedAdapter(SimulatedBrokerAdapter):
    def __init__(self, inner_client: object) -> None:
        super().__init__(initial_balance=10_000.0)
        self.mt5_client = inner_client


def _make_stub_gateway(*, is_live: bool = False) -> MagicMock:
    gw = MagicMock()
    gw.is_live_terminal_broker.return_value = is_live
    gw.create_terminal_client.return_value = SimpleNamespace(tag="local_mt5_terminal")
    gw.create_live_broker.return_value = SimpleNamespace(tag="live_mt5_broker")
    gw.create_rate_throttler.return_value = MagicMock()
    gw.idempotency = MagicMock()
    return gw


def test_execution_service_non_terminal_explicit_adapter_skips_local_mt5_spawn() -> None:
    """Passing a non-live broker_adapter without mt5_client binds sizer/gate/mt5 to that adapter."""
    gw = _make_stub_gateway(is_live=False)
    sim = SimulatedBrokerAdapter(initial_balance=10_000.0)

    svc = ExecutionService(
        settings={"paper_trading": {"enabled": True}},
        broker_adapter=sim,
        broker_gateway=gw,
    )

    assert svc.broker_adapter is sim
    assert svc.mt5 is sim
    assert svc.mt5_client is sim
    assert getattr(svc.sizer, "_mt5", None) is sim
    assert getattr(svc.gate, "_mt5", None) is sim
    gw.create_terminal_client.assert_not_called()
    gw.create_live_broker.assert_not_called()


def test_execution_service_remote_gateway_registry_skips_local_mt5_spawn() -> None:
    """Configuring remote_gateway adapter via BrokerAdapterRegistry must not spawn local MT5."""
    saved_adapters = dict(BrokerAdapterRegistry._adapters)
    saved_factories = dict(BrokerAdapterRegistry._adapter_factories)
    gw = _make_stub_gateway(is_live=False)
    remote = MT5RemoteGatewayAdapter(gateway_url="http://127.0.0.1:9999", api_token="tok")
    try:
        BrokerAdapterRegistry.register("remote_gateway", remote)
        svc = ExecutionService(
            settings={"execution": {"adapter_type": "remote_gateway"}, "paper_trading": {"enabled": False}},
            dry_run=False,
            broker_gateway=gw,
        )
        assert svc.broker_adapter is remote
        assert svc.mt5 is remote
        gw.create_terminal_client.assert_not_called()
    finally:
        BrokerAdapterRegistry._adapters = saved_adapters
        BrokerAdapterRegistry._adapter_factories = saved_factories


def test_execution_service_adapter_inner_mt5_client_preserved_over_wrapper() -> None:
    """When a non-live wrapper exposes .mt5_client, ExecutionService binds svc.mt5 to inner client."""
    gw = _make_stub_gateway(is_live=False)
    inner_client = SimpleNamespace(tag="inner_client")
    wrapper = _WrappedSimulatedAdapter(inner_client)

    svc = ExecutionService(
        settings={"paper_trading": {"enabled": True}},
        broker_adapter=wrapper,
        broker_gateway=gw,
    )

    assert svc.broker_adapter is wrapper
    assert svc.mt5 is inner_client
    gw.create_terminal_client.assert_not_called()


def test_execution_service_live_terminal_adapter_without_mt5_client_creates_terminal_client() -> None:
    """Live terminal adapters and empty default config still allocate create_terminal_client()."""
    gw_live = _make_stub_gateway(is_live=True)
    live_adapter = SimulatedBrokerAdapter(initial_balance=10_000.0)

    svc_live = ExecutionService(
        settings={"paper_trading": {"enabled": False}},
        broker_adapter=live_adapter,
        broker_gateway=gw_live,
    )
    assert svc_live.broker_adapter is live_adapter
    assert getattr(svc_live.mt5, "tag", None) == "local_mt5_terminal"
    gw_live.create_terminal_client.assert_called_once()
    gw_live.create_live_broker.assert_not_called()

    gw_default = _make_stub_gateway(is_live=False)
    svc_default = ExecutionService(
        settings={"paper_trading": {"enabled": True}},
        broker_gateway=gw_default,
    )
    assert getattr(svc_default.mt5, "tag", None) == "local_mt5_terminal"
    assert getattr(svc_default.broker_adapter, "tag", None) == "live_mt5_broker"
    gw_default.create_terminal_client.assert_called_once()
    gw_default.create_live_broker.assert_called_once()
