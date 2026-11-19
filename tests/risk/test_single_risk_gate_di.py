# ==============================================================================
# File: tests/risk/test_single_risk_gate_di.py
# ==============================================================================

"""Unit tests verifying Wave 3C single RiskGate DI wiring, FlashCrash cycle-breaking, and ModularRiskRegistry."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from monika.application.bootstrap import build_application_container, resolve_shared_risk_gate
from monika.application.scheduler.flash_crash_detector import FlashCrashDetector
from monika.application.scheduler.graph_cycle_scheduler import GraphCycleScheduler
from monika.core.contracts.plugin import PluginCategory, PluginMetadata
from monika.domain.risk.position_sizing import SizingResult
from monika.domain.risk.risk_gate import RiskGate
from monika.domain.risk.risk_rule_plugin import IRiskRulePlugin, ModularRiskRegistry, RiskRuleVerdict


class _DenyRule(IRiskRulePlugin):
    metadata = PluginMetadata(
        id="w3c_deny_rule",
        name="W3C Deny Rule",
        version="1.0.0",
        description="Blocks all trades for singleton registry verification",
        category=PluginCategory.RISK_RULE,
    )

    async def validate_pre_order(self, session, symbol, direction, sizing, account_equity=None, **kwargs):
        return RiskRuleVerdict(rule_id="w3c_deny_rule", passed=False, rejection_reason="blocked by singleton rule")


def _sample_sizing(symbol: str = "EURUSD") -> SizingResult:
    return SizingResult(
        symbol=symbol,
        direction="buy",
        entry_price=1.1000,
        stop_loss=1.0950,
        take_profit=1.1100,
        account_equity=10000.0,
        risk_percent=1.0,
        risk_amount_usd=100.0,
        sl_distance_price=0.0050,
        sl_distance_pips=50.0,
        pip_value_per_lot=10.0,
        raw_lots=0.1,
        recommended_lots=0.1,
        rr_ratio=2.0,
        is_valid=True,
    )


def test_single_risk_gate_shared_across_container_and_execution_service() -> None:
    settings = {"paper_trading": {"enabled": True, "initial_balance": 10000.0}}
    container = build_application_container(settings=settings)
    rg = container.get("risk_gate")
    exec_svc = container.get("execution_service")
    fc = container.get("flash_crash_detector")

    assert rg is not None
    assert exec_svc.risk_gate is rg
    assert exec_svc.gate is rg
    assert rg.flash_crash_detector is fc
    assert resolve_shared_risk_gate(settings=settings) is rg
    assert rg.modular_risk_registry is ModularRiskRegistry.get_instance()


def test_graph_cycle_scheduler_accepts_shared_risk_gate() -> None:
    settings = {"trading": {"asset_universe": ["EURUSD"], "paper_trading": {"enabled": True}}}
    rg = resolve_shared_risk_gate(settings=settings)
    sched = GraphCycleScheduler(settings=settings, dry_run=True, risk_gate=rg)
    assert sched.risk_gate is rg


@pytest.mark.asyncio
async def test_flash_crash_cooldown_fail_closed_in_live_without_detector() -> None:
    gate_live = RiskGate(settings={"paper_trading": {"enabled": False}}, flash_crash_detector=None)
    ok_live, reason_live = await gate_live._check_flash_crash_cooldown("XAUUSD", is_backtest=False)
    assert ok_live is False
    assert "unavailable" in reason_live.lower()

    ok_bt, _ = await gate_live._check_flash_crash_cooldown("XAUUSD", is_backtest=True)
    assert ok_bt is True

    gate_paper = RiskGate(settings={"paper_trading": {"enabled": True}}, flash_crash_detector=None)
    ok_paper, _ = await gate_paper._check_flash_crash_cooldown("XAUUSD", is_backtest=False)
    assert ok_paper is True


@pytest.mark.asyncio
async def test_flash_crash_detector_late_bound_breakeven_callback() -> None:
    detector = FlashCrashDetector(settings={})
    called: list[dict] = []

    async def _be_cb(**kwargs):
        called.append(kwargs)
        return {"success": True}

    mt5_mock = MagicMock()
    mt5_mock.get_current_price = AsyncMock(return_value={"bid": 2015.0, "ask": 2015.5})
    detector.set_breakeven_callback(_be_cb, mt5_client=mt5_mock)

    pos = SimpleNamespace(mt5_ticket=777, symbol="XAUUSD", direction="buy", entry_price=2000.0, sl=1990.0, tp=2040.0)
    mock_result = MagicMock()
    mock_result.scalars.return_value.all.return_value = [pos]
    mock_session = MagicMock()
    mock_session.execute = AsyncMock(return_value=mock_result)

    await detector._protect_open_positions(mock_session, "XAUUSD", None)
    assert len(called) == 1
    assert called[0]["ticket"] == 777
    assert called[0]["sl"] == 2000.0
    assert called[0]["requested_by"] == "flash_crash_detector"


@pytest.mark.asyncio
async def test_modular_risk_registry_singleton_enforced_by_risk_gate() -> None:
    registry = ModularRiskRegistry.get_instance()
    rule = _DenyRule()
    registry.register_rule(rule)
    try:
        gate = RiskGate(settings={"paper_trading": {"enabled": True}})
        with patch.object(gate, "_log_verdict", new=AsyncMock()):
            verdict = await gate.evaluate(
                session=None,
                symbol="EURUSD",
                direction="BUY",
                sizing=_sample_sizing(),
                account_equity=10000.0,
                is_backtest=True,
                is_paper=True,
            )
        assert verdict.approved is False
        assert "w3c_deny_rule" in verdict.checks_failed
    finally:
        registry.unregister_rule("w3c_deny_rule")


@pytest.mark.asyncio
async def test_is_trading_paused_public_helper() -> None:
    gate = RiskGate(settings={"paper_trading": {"enabled": True}})
    with patch.object(gate, "_check_not_paused", new=AsyncMock(return_value=(False, "paused"))):
        assert await gate.is_trading_paused(None) is True
    with patch.object(gate, "_check_not_paused", new=AsyncMock(return_value=(True, "active"))):
        assert await gate.is_trading_paused(None) is False
