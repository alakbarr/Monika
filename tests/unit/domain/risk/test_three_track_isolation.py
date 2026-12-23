"""Unit tests for Phase 1: Zero-Core-Harm 3-Track Isolation, Track-Local CPPI & Core Currency Reserve (100% branch cov)."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace

from monika.domain.risk.three_track_isolation import (
    DEFAULT_THREE_TRACK_BUDGETS,
    check_core_currency_reserve,
    check_three_track_admission,
    classify_three_track,
    evaluate_track_local_cppi,
)


def test_classify_three_track_all_sources() -> None:
    assert classify_three_track("fx_yield_carry_jpy") == "core"
    assert classify_three_track("crypto_donchian_h4") == "core"
    assert classify_three_track("sat_metals_squeeze_d1") == "satellite"
    assert classify_three_track("custom_user_1") == "satellite"
    assert classify_three_track("alpha_xau_1") == "satellite"
    assert classify_three_track(None, "catalog_satellite") == "satellite"
    assert classify_three_track("macro_regime_council") == "ai_council"
    assert classify_three_track("ai_discretionary") == "ai_council"
    assert classify_three_track(None, "llm_stage2") == "ai_council"
    assert classify_three_track("other_strat", None) == "satellite"
    assert classify_three_track(None, None) == "ai_council"


def test_core_currency_reserve_and_three_track_admission() -> None:
    # Core is NEVER blocked by non-core JPY/USD
    ok_core, r_core = check_core_currency_reserve(
        [{"symbol": "EURUSD", "source_strategy_id": "sat_fx_1"}],
        symbol="USDJPY",
        track="core",
    )
    assert ok_core is True and r_core == "core_currency_priority_granted"

    # Non-core blocked on JPY unconditionally
    ok_jpy, r_jpy = check_core_currency_reserve([], symbol="USDJPY", track="satellite")
    assert ok_jpy is False and "JPY" in r_jpy

    # Non-core allowed on non-USD/non-JPY symbol (e.g. XAUEUR)
    ok_eur, _ = check_core_currency_reserve([], symbol="XAUEUR", track="satellite")
    assert ok_eur is True

    # Non-core allowed 1 USD when open_usd == 0 (even if non-USD entries are open), blocked when open_usd >= 1
    ok_usd0, _ = check_core_currency_reserve(
        [{"symbol": "XAUEUR", "source_strategy_id": "sat_metals_1"}],
        symbol="XAUUSD",
        track="ai_council",
    )
    assert ok_usd0 is True
    ok_usd1, r_usd1 = check_core_currency_reserve(
        [SimpleNamespace(symbol="EURUSD", source_strategy_id="sat_fx_1", decision_source=None)],
        symbol="XAUUSD",
        track="ai_council",
    )
    assert ok_usd1 is False and "open_usd=1" in r_usd1

    # Fail-closed on invalid / NaN / bool / negative heat inputs
    for bad_val in (None, True, float("nan"), "bad", Decimal("-0.1")):
        ok_b, r_b = check_three_track_admission([], symbol="XAUEUR", candidate_risk_pct=bad_val)
        assert ok_b is False and r_b == "three_track_invalid_heat_fail_closed"

    # Concurrent cap: 6 satellites block 7th satellite, while Core still passes!
    sat_entries = [{"symbol": "XAUEUR", "source_strategy_id": f"sat_{i}"} for i in range(6)]
    ok_sat_cap, r_sat_cap = check_three_track_admission(
        sat_entries, symbol="XAUGBP", source_strategy_id="sat_7", candidate_risk_pct=Decimal("0.5")
    )
    assert ok_sat_cap is False and "concurrent_cap(satellite=6/6)" in r_sat_cap

    ok_core_pass, r_core_pass = check_three_track_admission(
        sat_entries, symbol="USDJPY", source_strategy_id="fx_yield_carry_jpy", candidate_risk_pct=Decimal("1.0")
    )
    assert ok_core_pass is True and "three_track_ok(core=0/24)" in r_core_pass

    # Daily heat cap & Open heat cap
    ok_day, r_day = check_three_track_admission(
        [],
        symbol="XAUEUR",
        source_strategy_id="sat_1",
        candidate_risk_pct=Decimal("0.5"),
        track_daily_heat_pct=Decimal("1.5"),
    )
    assert ok_day is False and "daily_heat_cap" in r_day

    ok_open, r_open = check_three_track_admission(
        [],
        symbol="XAUEUR",
        source_strategy_id="sat_1",
        candidate_risk_pct=Decimal("0.5"),
        track_open_heat_pct=Decimal("4.2"),
    )
    assert ok_open is False and "open_heat_cap" in r_open

    # Non-core currency reserve rejection through check_three_track_admission
    ok_ccy_rej, _ = check_three_track_admission([], symbol="EURJPY", source_strategy_id="sat_1")
    assert ok_ccy_rej is False


def test_track_local_cppi_isolation_and_crisis_hedge_floor() -> None:
    dt_wed = datetime(2026, 5, 6, 12, 0, tzinfo=timezone.utc)
    # Core at HWM gets full 1.0x+ even while Satellite is in -8% local drawdown!
    c_core = evaluate_track_local_cppi(
        track="core", track_equity=Decimal("10000"), track_hwm_equity=Decimal("10000"), utc_now=dt_wed
    )
    c_sat = evaluate_track_local_cppi(
        track="satellite", track_equity=Decimal("9200"), track_hwm_equity=Decimal("10000"), utc_now=dt_wed
    )
    assert c_core.multiplier >= Decimal("1.0")
    assert c_sat.multiplier < Decimal("0.50")

    # Crisis hedge floor keeps multiplier >= 0.85 even in severe drawdown
    c_hedge = evaluate_track_local_cppi(
        track="satellite",
        track_equity=Decimal("9100"),
        track_hwm_equity=Decimal("10000"),
        utc_now=dt_wed,
        crisis_hedge=True,
        budgets=DEFAULT_THREE_TRACK_BUDGETS,
    )
    assert c_hedge.multiplier == Decimal("0.85")
    assert "crisis_hedge_floor" in c_hedge.reason
