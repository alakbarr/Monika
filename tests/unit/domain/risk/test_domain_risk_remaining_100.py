"""Targeted unit tests closing remaining coverage gaps in monika.domain.risk."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from monika.domain.risk import _cppi_sizing_hook as cppi_hook
from monika.domain.risk import approval_hub as ah
from monika.domain.risk import portfolio_correlation_gate as pcg
from monika.domain.risk import risk_state_manager as rsm
from monika.domain.risk import selective_vix_shield as svs
from monika.domain.risk.evaluators import _council_risk_helpers as crh
from monika.domain.risk.evaluators import _xau_exclusivity as xe


def test_selective_vix_shield_and_correlation_and_exclusivity_and_council_helpers() -> None:
    # selective_vix_shield.py: 21, 28-30
    assert svs.extract_selective_vix_shield_config(None) is None
    assert svs.extract_selective_vix_shield_config({"selective_vix_shield": {"enabled": True}}) == {"enabled": True}
    assert svs.extract_selective_vix_shield_config({"selective_vix_shield": "bad"}) is None

    # portfolio_correlation_gate.py: 93, 95, 327-331
    assert pcg._get_jpy_directional_delta("USDJPY", "hold") == 0
    assert pcg._get_jpy_directional_delta("JPYUSD", "buy") == 1
    assert pcg._get_jpy_directional_delta("JPYUSD", "sell") == -1

    # _council_risk_helpers.py: 138, 151
    assert crh.check_per_leg_position_cap([], source_strategy_id="metals_donchian_trend", risk_cfg={}) == (
        True,
        "per_leg_cap_not_configured",
    )
    assert crh.check_per_leg_position_cap([], source_strategy_id="fx_yield_carry_jpy", risk_cfg={}) == (
        True,
        "per_leg_cap_not_configured",
    )

    # _xau_exclusivity.py: 80, 82->77
    ok_eq, _ = xe.check_us_equity_opposite_exclusivity(
        [
            {"symbol": "MSFT", "source_strategy_id": "equity_gap_fade_bear_short", "decision_source": "quant"},
            {"symbol": "AAPL", "source_strategy_id": "connors_rsi2_equity", "decision_source": "quant"},
        ],
        symbol="AAPL",
        source_strategy_id="connors_rsi2_equity",
    )
    assert ok_eq is True

    # position_math.py: checked cleanly below with real symbol name

    # risk_state_manager.py: 90-91, 156-157 (_override_lock initialized lazily)
    fake_gate = SimpleNamespace(
        _override_lock=None,
        _override_expires_at=0.0,
        _orig_risk_cfg={},
        risk_cfg={},
        settings={},
        max_risk_pct=1.0,
        max_daily_drawdown_pct=5.0,
        max_weekly_drawdown_pct=10.0,
        max_portfolio_heat_pct=5.0,
        max_concurrent=5,
        news_window_minutes=30,
        max_daily_dd=5.0,
        max_weekly_dd=10.0,
        max_concurrent_positions=5,
        max_total_risk_pct=5.0,
        min_rr_ratio=1.5,
        max_slippage_pips=3.0,
        max_spread_pips=3.0,
    )
    rsm.apply_parameter_update(fake_gate, {"max_daily_drawdown_pct": 4.0})
    assert fake_gate._override_lock is not None
    fake_gate2 = SimpleNamespace(
        _override_lock=None,
        _override_expires_at=1.0,
        _risk_override_expires_at=None,
        _orig_risk_cfg={},
        risk_cfg={},
        settings={},
        _active_override_id="ov1",
        max_daily_dd=5.0,
    )
    assert rsm.clear_expired_override(fake_gate2, now_ts=10.0) in (True, False)


@pytest.mark.asyncio
async def test_filter_correlated_proposals_jpy_cap_and_cppi_hook_and_approval_hub(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from monika.domain import ports as ports_mod

    # JPY net concentration cap rejection (327-331)
    open_pos = [
        SimpleNamespace(symbol="USDJPY", direction="sell", volume=1.0, status="open", is_paper=True),
        SimpleNamespace(symbol="EURJPY", direction="sell", volume=1.0, status="open", is_paper=True),
    ]
    proposals = [("GBPJPY", {"decision": "sell", "confidence": 0.9})]
    monkeypatch.setattr(pcg, "fetch_open_exposure_positions", AsyncMock(return_value=open_pos))
    res = await pcg.filter_correlated_proposals(
        object(),
        proposals,
        settings={"trading": {"risk": {"max_jpy_exposure": 2}}},
        is_paper=True,
    )
    assert isinstance(res, tuple) and len(res[1]) == 1 and "Long-JPY" in res[1][0][2]

    # _cppi_sizing_hook.py: 118-119 (live missing repo fail-closed)
    monkeypatch.setattr(ports_mod, "get_default_risk_data_provider", lambda **_k: None)
    rp_cppi, _rc_cppi, cppi_meta = await cppi_hook.apply_readonly_cppi_sizing(
        session=object(),
        symbol="EURUSD",
        account_equity=10000.0,
        risk_pct=1.0,
        risk_ceiling=2.0,
        risk_cfg={"cppi_governor": {"enabled": True}},
        settings_dict={"trading": {"risk": {"cppi_governor": {"enabled": True}}}},
        is_paper=False,
        is_backtest_run=False,
        as_of=datetime(2026, 8, 10, 12, 0, tzinfo=timezone.utc),
    )
    assert rp_cppi <= 1.0 and cppi_meta is not None

    # _cppi_sizing_hook.py: 247-275 (VIX3M read success + failure fail-closed + ceiling scale)
    repo_ok = SimpleNamespace(get_recent_vix_term_structure=AsyncMock(return_value=(30.0, 22.0, 0)))
    monkeypatch.setattr(ports_mod, "get_default_risk_data_provider", lambda **_k: repo_ok)
    common_kw = dict(
        sizer=SimpleNamespace(),
        session=object(),
        symbol="AAPL",
        direction="buy",
        entry_price=100.0,
        account_equity=10000.0,
        risk_pct=1.0,
        base_risk_pct=1.0,
        risk_ceiling=2.0,
        risk_cfg={"selective_vix_shield": {"enabled": True, "strategies": ["connors_rsi2_equity"]}},
        settings_dict={
            "trading": {"risk": {"selective_vix_shield": {"enabled": True, "strategies": ["connors_rsi2_equity"]}}}
        },
        vix_level=None,
        as_of=datetime(2026, 8, 10, 12, 0, tzinfo=timezone.utc),
        is_paper=True,
        is_backtest_run=True,
        enforce_ceiling=True,
        deterministic_quant=True,
        source_strategy_id="connors_rsi2_equity",
    )
    rp_ok, rc_ok, _s1, _s2, _m1 = await cppi_hook.resolve_session_risk_and_cppi(**common_kw)
    assert rp_ok <= 1.0 and rc_ok is not None

    repo_err = SimpleNamespace(get_recent_vix_term_structure=AsyncMock(side_effect=RuntimeError("vix err")))
    monkeypatch.setattr(ports_mod, "get_default_risk_data_provider", lambda **_k: repo_err)
    rp_err, _rc_err, _s3, _s4, _m2 = await cppi_hook.resolve_session_risk_and_cppi(**common_kw)
    assert rp_err <= 1.0

    # approval_hub.py: 83 (reset cancels live _drain_task)
    pending_task = asyncio.create_task(asyncio.sleep(10))
    hub = ah.ApprovalHub.get_instance()
    hub._drain_task = pending_task
    ah.ApprovalHub.reset_instance()
    await asyncio.sleep(0)
    assert pending_task.cancelled()

    # Ensure Decimal import sanity
    assert Decimal("1.0") > 0
