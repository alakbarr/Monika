"""
Unit tests for modular telegram command descriptors and routing (telegram_bot/handlers/).
"""

import pytest
from monika.interfaces.telegram.handlers import TRADING_COMMAND_DESCRIPTORS
from monika.interfaces.telegram.command_router import COMMAND_REGISTRY, DIRECT_COMMANDS


def test_trading_command_descriptors_integrity():
    assert "pause" in TRADING_COMMAND_DESCRIPTORS
    assert "kill" in TRADING_COMMAND_DESCRIPTORS
    assert "resume" in TRADING_COMMAND_DESCRIPTORS
    assert TRADING_COMMAND_DESCRIPTORS["pause"].admin_only is True
    assert TRADING_COMMAND_DESCRIPTORS["kill"].admin_only is True
    assert TRADING_COMMAND_DESCRIPTORS["orders"].admin_only is False


def test_market_command_descriptors_integrity():
    for cmd in ("status", "positions", "vix", "brief"):
        assert COMMAND_REGISTRY.get(cmd) is not None
    status_spec = COMMAND_REGISTRY.get("status")
    assert status_spec is not None and status_spec.admin_only is False


def test_system_command_descriptors_integrity():
    for cmd in ("start", "help", "stats", "backtest", "profile"):
        assert COMMAND_REGISTRY.get(cmd) is not None
    backtest_spec = COMMAND_REGISTRY.get("backtest")
    profile_spec = COMMAND_REGISTRY.get("profile")
    assert backtest_spec is not None and backtest_spec.admin_only is True
    assert profile_spec is not None and profile_spec.admin_only is True


def test_cross_consistency_with_direct_commands():
    # Verify critical admin commands in descriptors and COMMAND_REGISTRY match DIRECT_COMMANDS
    for name, desc in TRADING_COMMAND_DESCRIPTORS.items():
        if name in DIRECT_COMMANDS:
            assert desc.admin_only == DIRECT_COMMANDS[name]["admin_only"]
    for spec in COMMAND_REGISTRY.specs:
        if spec.name in DIRECT_COMMANDS:
            assert spec.admin_only == DIRECT_COMMANDS[spec.name]["admin_only"]


def test_command_registry_contains_profile_and_strategy():
    from monika.interfaces.telegram.command_router import COMMAND_REGISTRY

    assert COMMAND_REGISTRY.get("profile") is not None
    assert COMMAND_REGISTRY.get("strategies") is not None
