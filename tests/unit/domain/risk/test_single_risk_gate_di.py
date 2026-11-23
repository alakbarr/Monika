# ==============================================================================
# File: tests/risk/test_single_risk_gate_di.py
# ==============================================================================

"""Unit tests verifying Wave 3C single RiskGate DI wiring, FlashCrash cycle-breaking, and ModularRiskRegistry."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from monika.application.bootstrap import build_application_container, resolve_shared_risk_gate
from monika.application.scheduler.flash_crash_detector import FlashCrashDetector
from monika.application.scheduler.graph_cycle_scheduler import GraphCycleScheduler
from monika.core.contracts.plugin import PluginCategory, PluginMetadata
from monika.domain.risk.position_sizing import SizingResult
from monika.domain.risk.risk_gate import RiskGate
from monika.domain.risk.risk_rule_plugin import IRiskRulePlugin, ModularRiskRegistry, RiskRuleVerdict
from monika.infrastructure.database.domain_models.market import PriceOHLCV, TechnicalIndicator
from monika.infrastructure.database.domain_models.system import SystemConfig
from monika.infrastructure.database.domain_models.trading import Position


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


class _FakeMt5QuoteClient:
    async def get_current_price(self, symbol: str) -> dict:
        return {"bid": 2015.0, "ask": 2015.5}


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
async def test_flash_crash_cooldown_fail_closed_in_live_without_detector(db_session) -> None:
    gate_live = RiskGate(settings={"paper_trading": {"enabled": False}}, flash_crash_detector=None)
    verdict_live = await gate_live.evaluate(
        session=db_session,
        symbol="XAUUSD",
        direction="buy",
        sizing=_sample_sizing("XAUUSD"),
        account_equity=10000.0,
        is_backtest=False,
        is_paper=False,
    )
    assert verdict_live.approved is False
    assert "flash_crash_cooldown" in verdict_live.checks_failed
    assert any("unavailable" in r.lower() for r in verdict_live.rejection_reasons)

    verdict_bt = await gate_live.evaluate(
        session=db_session,
        symbol="XAUUSD",
        direction="buy",
        sizing=_sample_sizing("XAUUSD"),
        account_equity=10000.0,
        is_backtest=True,
    )
    assert "flash_crash_cooldown" in verdict_bt.checks_passed

    gate_paper = RiskGate(settings={"paper_trading": {"enabled": True}}, flash_crash_detector=None)
    verdict_paper = await gate_paper.evaluate(
        session=db_session,
        symbol="XAUUSD",
        direction="buy",
        sizing=_sample_sizing("XAUUSD"),
        account_equity=10000.0,
        is_backtest=False,
        is_paper=True,
    )
    assert "flash_crash_cooldown" in verdict_paper.checks_passed


@pytest.mark.asyncio
async def test_flash_crash_detector_late_bound_breakeven_callback(db_session) -> None:
    now = datetime.now(timezone.utc)
    db_session.add(
        TechnicalIndicator(
            symbol="XAUUSD",
            timeframe="H1",
            timestamp=now - timedelta(minutes=5),
            indicator_name="ATR_14",
            value_json="5.0",
        )
    )
    db_session.add(
        PriceOHLCV(
            symbol="XAUUSD",
            timeframe="M15",
            timestamp=now - timedelta(minutes=2),
            open=2000.0,
            high=2060.0,
            low=1990.0,
            close=2055.0,
            volume=100.0,
        )
    )
    db_session.add(
        Position(
            mt5_ticket=777,
            symbol="XAUUSD",
            direction="buy",
            volume=0.1,
            entry_price=2000.0,
            sl=1990.0,
            tp=2040.0,
            status="open",
            is_paper=True,
        )
    )
    await db_session.commit()

    detector = FlashCrashDetector(
        settings={"trading": {"asset_universe": ["XAUUSD"], "risk": {"paper_trading": {"enabled": True}}}}
    )
    called: list[dict] = []

    async def _be_cb(**kwargs):
        called.append(kwargs)
        return {"success": True}

    detector.set_breakeven_callback(_be_cb, mt5_client=_FakeMt5QuoteClient())

    alerts = await detector.check(db_session)
    assert len(alerts) == 1
    assert alerts[0]["symbol"] == "XAUUSD"
    assert detector.is_symbol_blocked("XAUUSD") is True
    assert len(called) == 1
    assert called[0]["ticket"] == 777
    assert called[0]["sl"] == 2000.0
    assert called[0]["requested_by"] == "flash_crash_detector"


@pytest.mark.asyncio
async def test_modular_risk_registry_singleton_enforced_by_risk_gate(db_session) -> None:
    registry = ModularRiskRegistry.get_instance()
    rule = _DenyRule()
    registry.register_rule(rule)
    try:
        gate = RiskGate(settings={"paper_trading": {"enabled": True}})
        verdict = await gate.evaluate(
            session=db_session,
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
async def test_is_trading_paused_public_helper(db_session) -> None:
    gate = RiskGate(settings={"paper_trading": {"enabled": True}})
    cfg = SystemConfig(key="manual_trading_paused", value="true:maintenance")
    db_session.add(cfg)
    await db_session.commit()

    assert await gate.is_trading_paused(db_session) is True

    cfg.value = "false"
    await db_session.commit()

    assert await gate.is_trading_paused(db_session) is False
