"""Unit tests for Wave 1A frozen contracts: namespaced ticket locks & hybrid v5 config schemas."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from monika.core.config._schemas_platform import ZomaVisualAuditorConfig
from monika.core.config._schemas_timesfm import TimesFMConfig
from monika.core.config._schemas_trading import (
    CostTrackingConfig,
    RiskConfig,
    SchedulerConfig,
    TradingConfig,
    TradingScheduleConfig,
    TrailingStopConfig,
)
from monika.core.config.key_validator import DYNAMIC_KEYS
from monika.core.primitives.async_locks import get_shared_ticket_lock


@pytest.mark.asyncio
async def test_shared_ticket_lock_namespaces_paper_and_live() -> None:
    live_lock = get_shared_ticket_lock(4242)
    live_lock_explicit = get_shared_ticket_lock(4242, is_paper=False)
    paper_lock = get_shared_ticket_lock(4242, is_paper=True)

    assert live_lock is live_lock_explicit
    assert paper_lock is not live_lock


def test_risk_config_dual_track_validators_accept_valid_and_reject_overflow() -> None:
    valid = RiskConfig(
        max_concurrent_positions=28,
        quant_max_concurrent=24,
        ai_council_max_concurrent=4,
        max_daily_new_entry_heat_pct=8.5,
        quant_daily_new_entry_heat_pct=6.5,
        ai_daily_new_entry_heat_pct=2.0,
        max_daily_trades=35,
        quant_max_daily_trades=30,
        ai_max_daily_trades=5,
        max_single_trade_risk_pct=1.85,
    )
    assert valid.quant_max_concurrent == 24
    assert valid.max_single_trade_risk_pct == 1.85

    with pytest.raises(ValidationError, match="max_concurrent_positions"):
        RiskConfig(max_concurrent_positions=20, quant_max_concurrent=18, ai_council_max_concurrent=4)

    with pytest.raises(ValidationError, match="max_daily_new_entry_heat_pct"):
        RiskConfig(
            max_daily_new_entry_heat_pct=8.5,
            quant_daily_new_entry_heat_pct=7.0,
            ai_daily_new_entry_heat_pct=2.0,
        )

    with pytest.raises(ValidationError, match="max_daily_trades"):
        RiskConfig(max_daily_trades=30, quant_max_daily_trades=28, ai_max_daily_trades=5)


def test_wave1a_auxiliary_schema_defaults_and_dynamic_keys() -> None:
    tfm = TimesFMConfig()
    assert tfm.outage_policy == "defensive_scale"
    assert tfm.prewarm_enabled is True
    assert tfm.prewarm_abort_et == "09:25"
    assert tfm.prewarm_max_equities == 36

    zoma = ZomaVisualAuditorConfig()
    assert zoma.visual_conviction_auto_promote_approved is False

    cost = CostTrackingConfig()
    assert cost.quant_audit_daily_budget_usd == 0.60
    assert cost.quant_audit is None

    assert SchedulerConfig().brief_reuse_hours == 2.0
    assert TradingScheduleConfig().brief_reuse_hours == 2.0
    assert TrailingStopConfig().sleeve_exit_engine_enabled is True

    trading = TradingConfig()
    assert trading.previous_decision_mode is None
    assert trading.macro_conditional_rebuttal_enabled is True

    for key in (
        "trading.previous_decision_mode",
        "trading.macro_conditional_rebuttal_enabled",
        "trading.risk.quant_max_concurrent",
        "trading.risk.quant_daily_new_entry_heat_pct",
        "trading.risk.ai_daily_new_entry_heat_pct",
        "trading.risk.quant_max_daily_trades",
        "trading.risk.ai_max_daily_trades",
        "trading.risk.max_single_trade_risk_pct",
    ):
        assert key in DYNAMIC_KEYS
