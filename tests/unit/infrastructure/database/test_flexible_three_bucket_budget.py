"""Tests for Flexible On/Off 3-Bucket AI Budget (trading / general / autonomous)."""

from __future__ import annotations

from datetime import datetime, UTC
from types import SimpleNamespace
from unittest.mock import patch

import pytest
import sqlalchemy as sa

from monika.infrastructure.adapters.settings_runtime_adapter import InfrastructureSettingsRuntimeAdapter
from monika.infrastructure.database._cost_tracker_buckets import (
    AUTONOMOUS_SUBSYSTEMS,
    build_bucket_sql_filter,
    resolve_bucket_for_usage,
    resolve_bucket_limits,
)
from monika.infrastructure.database.cost_tracker import CostTracker
from monika.infrastructure.database.models import SystemConfig, TokenUsageLog
from monika.infrastructure.providers.failover.cooldown_state import resolve_budget_bucket


def test_three_bucket_partition_and_flexible_limits() -> None:
    assert resolve_bucket_for_usage("stage1_fundamental", "stage1") == "trading"
    assert resolve_bucket_for_usage("coding_agent", "system") == "general"
    for sub in AUTONOMOUS_SUBSYSTEMS:
        # Even if role is a trading or general role, autonomous subsystem isolates it cleanly
        assert resolve_bucket_for_usage("stage1_fundamental", sub) == "autonomous"
        assert resolve_bucket_for_usage("plan_architect", sub) == "autonomous"

    assert resolve_budget_bucket("stage1_fundamental", "self_healing") == "autonomous"
    assert resolve_budget_bucket("coding_agent") == "general"
    assert resolve_budget_bucket("stage2_per_asset_primary") == "trading"

    # Master enforce=False overrides ALL buckets even when bucket enforce=True
    cfg_off = {
        "enforce": False,
        "trading": {"enforce": True, "daily_budget_usd": 1.0},
        "general": {"enforce": True, "daily_budget_usd": 2.0},
        "autonomous": {"enforce": True, "daily_budget_usd": 3.0},
    }
    for b in ("trading", "general", "autonomous"):
        enf, _, _, _ = resolve_bucket_limits(cfg_off, b)
        assert enf is False

    # Default autonomous bucket: enforce=False, $0.0 unlimited
    enf_a, da, wa, ma = resolve_bucket_limits({"enforce": True}, "autonomous")
    assert enf_a is False and da == 0.0 and wa == 0.0 and ma == 0.0

    # User enables autonomous with arbitrary high caps
    cfg_custom = {
        "enforce": True,
        "autonomous": {
            "enforce": True,
            "daily_budget_usd": 2500.0,
            "weekly_budget_usd": 10000.0,
            "monthly_budget_usd": 50000.0,
        },
    }
    enf_ac, d_ac, w_ac, m_ac = resolve_bucket_limits(cfg_custom, "autonomous")
    assert enf_ac is True and d_ac == 2500.0 and w_ac == 10000.0 and m_ac == 50000.0
    # Trading fallback to root cost_cfg and general/custom defaults
    assert resolve_bucket_limits({"enforce": True, "daily_budget_usd": 7.0}, "trading")[1] == 7.0
    assert resolve_bucket_limits({"enforce": True}, "general")[1] == 10.0
    assert resolve_bucket_limits({"enforce": True}, "custom")[1] > 0
    assert build_bucket_sql_filter(TokenUsageLog, "unknown_bucket") is None


@pytest.mark.asyncio
async def test_cost_tracker_three_bucket_sql_isolation_and_hydration(db_session) -> None:
    CostTracker.invalidate_cache()
    now = datetime.now(UTC)
    db_session.add_all(
        [
            TokenUsageLog(
                provider="openrouter",
                model_name="paid-x",
                task_name="t1",
                task_role="stage1_fundamental",
                subsystem="stage1",
                input_tokens=100,
                output_tokens=50,
                total_tokens=150,
                cost_estimate=1.20,
                is_paid=True,
                timestamp=now,
            ),
            TokenUsageLog(
                provider="openrouter",
                model_name="paid-x",
                task_name="t2",
                task_role="coding_agent",
                subsystem="chat",
                input_tokens=100,
                output_tokens=50,
                total_tokens=150,
                cost_estimate=0.80,
                is_paid=True,
                timestamp=now,
            ),
            TokenUsageLog(
                provider="openrouter",
                model_name="paid-x",
                task_name="t3",
                task_role="plan_architect",
                subsystem="autonomous_orchestrator",
                input_tokens=100,
                output_tokens=50,
                total_tokens=150,
                cost_estimate=2.50,
                is_paid=True,
                timestamp=now,
            ),
        ]
    )
    await db_session.commit()

    # Strict $1.00 trading cap vs $2.50 autonomous spend must NOT cross-contaminate trading!
    settings = {
        "cost_tracking": {
            "enforce": True,
            "trading": {"enforce": True, "daily_budget_usd": 1.0, "weekly_budget_usd": 5.0, "monthly_budget_usd": 10.0},
            "general": {
                "enforce": True,
                "daily_budget_usd": 5.0,
                "weekly_budget_usd": 10.0,
                "monthly_budget_usd": 20.0,
            },
            "autonomous": {"enforce": False},
        }
    }
    hydrated = await CostTracker.hydrate_pause_cache(db_session, settings)
    assert hydrated["trading"] is True
    assert hydrated["general"] is False
    assert hydrated["autonomous"] is False
    assert CostTracker.is_budget_paused_cached("autonomous") is False

    # Now user disables master budget -> ALL 4 buckets unpause automatically
    settings_unlimited = {"cost_tracking": {"enforce": False}}
    hydrated_unlim = await CostTracker.hydrate_pause_cache(db_session, settings_unlimited)
    assert hydrated_unlim == {"trading": False, "quant_audit": False, "general": False, "autonomous": False}

    # Clear pause on autonomous explicitly
    await CostTracker.clear_budget_pause(db_session, bucket="autonomous")
    cfg_row = (
        await db_session.execute(sa.select(SystemConfig).where(SystemConfig.key == "budget_pause_autonomous"))
    ).scalar_one_or_none()
    if cfg_row is not None:
        assert cfg_row.value == "false"

    # SettingsRuntimeAdapter returns all 3 buckets
    class _Ctx:
        async def __aenter__(self):
            return db_session

        async def __aexit__(self, *args):
            return False

    adapter = InfrastructureSettingsRuntimeAdapter()
    with patch("monika.infrastructure.adapters.settings_runtime_adapter.get_session", return_value=_Ctx()):
        status = await adapter.get_budget_status(settings=settings_unlimited)
    assert set(status.keys()) == {"trading", "general", "autonomous", "rolling_7d"}
    _ = SimpleNamespace(status=status)
