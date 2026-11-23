# ==============================================================================
# File: tests/test_bootstrap_composition_root.py
# Description: Unit tests for Unified Application Composition Root & ServiceContainer
# ==============================================================================

import pytest
from unittest.mock import MagicMock, patch

from monika.application.bootstrap import (
    BootstrapRuntime,
    bootstrap_runtime,
    bootstrap_application,
    build_application_container,
)
from monika.core.container import ServiceContainer


def test_bootstrap_runtime_lifecycle():
    BootstrapRuntime.reset()
    assert not BootstrapRuntime.is_initialized()
    bootstrap_runtime()
    assert BootstrapRuntime.is_initialized()
    # Idempotent call
    bootstrap_runtime()
    assert BootstrapRuntime.is_initialized()


def test_build_application_container_default():
    settings = {
        "trading": {"symbols": ["EURUSD"]},
        "execution": {"mode": "paper"},
    }
    container = build_application_container(settings=settings)
    assert isinstance(container, ServiceContainer)

    # Core settings and registry
    assert container.get("settings") == settings
    assert container.get("event_bus") is not None
    assert container.get("task_registry") is not None
    assert container.get("activity_logger") is not None

    # Core risk, execution, and registry wiring (zero-arg dummy service factories removed in R4.1)
    assert container.get("position_sizer") is not None
    assert container.get("risk_gate") is not None
    assert container.get("execution_service") is not None
    assert container.get("broker_registry") is not None
    assert container.get("execution_service").sizer is container.get("position_sizer")
    assert container.get("execution_service").risk_gate is container.get("risk_gate")
    assert container.get("risk_gate")._get_sizer() is container.get("position_sizer")
    assert not hasattr(ServiceContainer, "event_store")
    assert not hasattr(ServiceContainer, "plugin_manager")


def test_build_application_container_with_overrides():
    mock_mt5 = MagicMock()
    mock_risk = MagicMock()
    overrides = {
        "mt5_client": mock_mt5,
        "risk_gate": mock_risk,
        "custom_marker": "active",
    }
    container = build_application_container(
        settings={"env": "test"},
        overrides=overrides,
    )
    assert container.get("mt5_client") is mock_mt5
    assert container.get("risk_gate") is mock_risk
    assert container.get("custom_marker") == "active"


def test_bootstrap_application_one_shot():
    with patch("monika.application.bootstrap.bootstrap_runtime") as mock_boot:
        settings = {"test": True}
        container = bootstrap_application(settings=settings)
        mock_boot.assert_called_once()
        assert container.get("settings") == settings


def test_shared_resolvers_and_broker_registry_wiring():
    from monika.application.bootstrap import (
        resolve_shared_execution_service,
        resolve_shared_position_sizer,
        resolve_shared_risk_gate,
    )
    from monika.application.execution.broker_registry import BrokerAdapterRegistry, _register_builtins
    from monika.infrastructure.brokers.broker_adapter import SimulatedBrokerAdapter

    BrokerAdapterRegistry.reset()
    _register_builtins()
    try:
        settings = {"trading": {"symbols": ["EURUSD"]}, "paper_trading": {"enabled": True}}
        container = build_application_container(settings=settings)

        reg = container.get("broker_registry")
        assert reg is BrokerAdapterRegistry
        active = BrokerAdapterRegistry.get_active()
        assert isinstance(active, SimulatedBrokerAdapter)

        assert resolve_shared_position_sizer(settings=settings) is container.get("position_sizer")
        assert resolve_shared_risk_gate(settings=settings) is container.get("risk_gate")
        assert resolve_shared_execution_service(settings=settings) is container.get("execution_service")
    finally:
        BrokerAdapterRegistry.reset()
        _register_builtins()
