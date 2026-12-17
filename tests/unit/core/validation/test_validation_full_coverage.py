"""Full statement and branch coverage tests for monika.core.validation."""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest

from monika.core.validation.indicator_sanitizer import safe_float
from monika.core.validation.market_calendar import (
    _observed_date,
    is_equity_market_closed,
    is_forex_market_closed,
    is_market_reopen_window,
    is_nyse_holiday,
)
from monika.core.validation.tool_response_validator import ToolResponseValidator


def test_indicator_sanitizer_all_branches() -> None:
    assert safe_float({"rsi": "55.5"}, field_name="rsi") == 55.5
    assert safe_float({"value": 42}) == 42.0
    assert safe_float("bad", default=-1.0) == -1.0
    assert safe_float(float("nan"), default=0.0) == 0.0
    assert safe_float(float("inf"), default=None) is None
    assert safe_float(3.25) == 3.25


def test_market_calendar_all_branches() -> None:
    # _observed_date Saturday -> Friday, Sunday -> Monday, weekday -> unchanged
    assert _observed_date(date(2026, 7, 4)) == date(2026, 7, 3)  # Sat
    assert _observed_date(date(2023, 1, 1)) == date(2023, 1, 2)  # Sun
    assert _observed_date(date(2026, 7, 6)) == date(2026, 7, 6)  # Mon

    # NYSE holidays
    assert is_nyse_holiday(date(2026, 12, 25)) is True
    assert is_nyse_holiday(date(2026, 4, 3)) is True  # Good Friday 2026
    assert is_nyse_holiday(date(2026, 4, 2)) is False

    # Equity market closed: naive & aware, weekend, holiday, pre-market, open, after-hours
    assert is_equity_market_closed(datetime(2026, 4, 4, 15, 0)) is True  # Sat
    assert is_equity_market_closed(datetime(2026, 12, 25, 16, 0, tzinfo=UTC)) is True  # Christmas
    assert is_equity_market_closed(datetime(2026, 4, 2, 12, 0, tzinfo=UTC)) is True  # 08:00 ET pre-market
    assert is_equity_market_closed(datetime(2026, 4, 2, 15, 0, tzinfo=UTC)) is False  # 11:00 ET open
    assert is_equity_market_closed(datetime(2026, 4, 2, 21, 0, tzinfo=UTC)) is True  # 17:00 ET after-hours

    # Forex closed & reopen window
    assert is_forex_market_closed(datetime(2026, 4, 3, 22, 0)) is True  # Fri 22:00 UTC
    assert is_forex_market_closed(datetime(2026, 4, 4, 10, 0, tzinfo=UTC)) is True  # Sat
    assert is_forex_market_closed(datetime(2026, 4, 5, 21, 0, tzinfo=UTC)) is True  # Sun 21:00 UTC
    assert is_forex_market_closed(datetime(2026, 4, 5, 22, 0, tzinfo=UTC)) is False  # Sun 22:00 UTC open

    assert is_market_reopen_window(datetime(2026, 4, 5, 22, 30, tzinfo=UTC)) is True
    assert is_market_reopen_window(datetime(2026, 4, 6, 3, 30, tzinfo=UTC)) is True
    assert is_market_reopen_window(datetime(2026, 4, 6, 5, 0, tzinfo=UTC)) is False


def test_tool_response_validator_all_branches() -> None:
    non_dict: object = "bad"
    res, ok, msg = ToolResponseValidator.validate_and_sanitize("get_atr", non_dict)
    assert ok is False and "non-dict" in msg

    _, ok, msg = ToolResponseValidator.validate_and_sanitize("get_atr", {"error": "down"})
    assert ok is False and "error: down" in msg

    _, ok, msg = ToolResponseValidator.validate_and_sanitize("get_fundamental_brief", {"currency_bias": "bull"})
    assert ok is False and "missing:" in msg

    # Range check failures: bool, non-finite, non-positive, missing key, valid (including BTCUSD >10k & dict value)
    _, ok, _ = ToolResponseValidator.validate_and_sanitize("get_atr", {"atr_14": True})
    assert ok is False
    _, ok, _ = ToolResponseValidator.validate_and_sanitize("get_atr", {"atr_14": float("nan")})
    assert ok is False
    _, ok, _ = ToolResponseValidator.validate_and_sanitize("get_atr", {"atr_14": -1.0})
    assert ok is False
    _, ok, _ = ToolResponseValidator.validate_and_sanitize("get_atr", {"atr_14": 0.0})
    assert ok is False
    _, ok, _ = ToolResponseValidator.validate_and_sanitize("get_atr", {})
    assert ok is False
    out, ok, _ = ToolResponseValidator.validate_and_sanitize("get_atr", {"atr_14": 1.2})
    assert ok is True and out["_validated"] is True
    out_btc, ok_btc, _ = ToolResponseValidator.validate_and_sanitize("get_atr", {"atr_14": 15000.0})
    assert ok_btc is True and out_btc["_validated"] is True
    out_dict, ok_dict, _ = ToolResponseValidator.validate_and_sanitize("get_atr", {"atr_14": {"value": 0.0025}})
    assert ok_dict is True and out_dict["_validated"] is True

    # Live fundamental brief shape + classic shape
    out_brief, ok_brief, _ = ToolResponseValidator.validate_and_sanitize(
        "get_fundamental_brief",
        {"brief_id": 12, "generated_at": "2026-12-01T00:00:00+00:00", "staleness_warning": ""},
    )
    assert ok_brief is True and out_brief["_validated"] is True
    _, ok_brief_crit, _ = ToolResponseValidator.validate_and_sanitize(
        "get_fundamental_brief",
        {
            "brief_id": 12,
            "generated_at": "2026-12-01T00:00:00+00:00",
            "staleness_warning": "CRITICAL: Brief is 14h old",
        },
    )
    assert ok_brief_crit is False

    # DXY [60, 150] + staleness_note + Treasury yields recursive NaN guard
    out_dxy, ok_dxy, _ = ToolResponseValidator.validate_and_sanitize(
        "get_dxy", {"latest": {"close": 65.0}, "trend_5d": "weakening", "staleness_note": "Weekend: Friday close"}
    )
    assert ok_dxy is True and out_dxy["_validated"] is True
    _, ok_dxy_low, _ = ToolResponseValidator.validate_and_sanitize(
        "get_dxy", {"latest": {"close": 55.0}, "trend_5d": "weakening"}
    )
    assert ok_dxy_low is False
    _, ok_y_nan, msg_y_nan = ToolResponseValidator.validate_and_sanitize(
        "get_treasury_yields", {"yields_by_tenor": {"10Y": [{"date": "2026-12-01", "yield_pct": float("nan")}]}}
    )
    assert ok_y_nan is False and "non-finite" in msg_y_nan
    _, ok_y_miss, msg_y_miss = ToolResponseValidator.validate_and_sanitize("get_treasury_yields", {})
    assert ok_y_miss is False and "missing:" in msg_y_miss
    assert ToolResponseValidator.find_non_finite_path(("a", [{"x": float("inf")}])) == "$[1][0].x"

    # Swing points & SMC zones live contracts
    out_sw, ok_sw, _ = ToolResponseValidator.validate_and_sanitize(
        "get_swing_points", {"symbol": "EURUSD", "swing_points": [{"type": "HIGH", "price": 1.105}]}
    )
    assert ok_sw is True and out_sw["_validated"] is True
    out_sw_leg, ok_sw_leg, _ = ToolResponseValidator.validate_and_sanitize(
        "get_swing_points", {"swing_highs": [1.1], "swing_lows": [1.0]}
    )
    assert ok_sw_leg is True and out_sw_leg["_validated"] is True
    _, ok_sw_bad_type, _ = ToolResponseValidator.validate_and_sanitize("get_swing_points", {"swing_points": "bad"})
    assert ok_sw_bad_type is False
    _, ok_sw_bad_elem, _ = ToolResponseValidator.validate_and_sanitize("get_swing_points", {"swing_points": ["bad"]})
    assert ok_sw_bad_elem is False
    _, ok_sw_bad_px, _ = ToolResponseValidator.validate_and_sanitize(
        "get_swing_points", {"swing_points": [{"price": -1.0}]}
    )
    assert ok_sw_bad_px is False

    out_smc, ok_smc, _ = ToolResponseValidator.validate_and_sanitize(
        "get_smc_zones", {"symbol": "XAUUSD", "order_blocks": [], "fvg_zones": []}
    )
    assert ok_smc is True and out_smc["_validated"] is True
    _, ok_smc_bad, _ = ToolResponseValidator.validate_and_sanitize(
        "get_smc_zones", {"order_blocks": "not_list", "fvg_zones": []}
    )
    assert ok_smc_bad is False

    # Stale checks
    stale_base = {"indicators": {}, "symbol": "EURUSD", "timeframe": "H1"}
    _, ok, _ = ToolResponseValidator.validate_and_sanitize(
        "get_technical_indicators", {**stale_base, "staleness_warning": "STALE DATA detected"}
    )
    assert ok is False
    _, ok, _ = ToolResponseValidator.validate_and_sanitize(
        "get_technical_indicators", {**stale_base, "staleness_warning": "minor delay note"}
    )
    assert ok is True

    # Price history custom validator all branches (dict, list[dict], CSV str, and error forms)
    _, ok, _ = ToolResponseValidator.validate_and_sanitize("get_price_history", {"symbol": "X", "timeframe": "H1"})
    assert ok is False
    _, ok, _ = ToolResponseValidator.validate_and_sanitize(
        "get_price_history", {"symbol": "X", "timeframe": "H1", "bars": "bad"}
    )
    assert ok is False
    _, ok, _ = ToolResponseValidator.validate_and_sanitize("get_price_history", 12345)
    assert ok is False
    _, ok, _ = ToolResponseValidator.validate_and_sanitize("get_price_history", "")
    assert ok is False
    _, ok, _ = ToolResponseValidator.validate_and_sanitize("get_price_history", "time,O,H,L,C,V")
    assert ok is False
    _, ok, _ = ToolResponseValidator.validate_and_sanitize("get_price_history", "time,O,H,L,C,V\nbad_row")
    assert ok is False
    csv_ok, ok, _ = ToolResponseValidator.validate_and_sanitize(
        "get_price_history", "time,O,H,L,C,V\n2026-01-01,1.0,1.2,0.9,1.1,100"
    )
    assert ok is True and isinstance(csv_ok, str)
    list_ok, ok, _ = ToolResponseValidator.validate_and_sanitize(
        "get_price_history", [{"open": 1.0, "high": 1.2, "low": 0.9, "close": 1.1}]
    )
    assert ok is True and isinstance(list_ok, list)
    _, ok, _ = ToolResponseValidator.validate_and_sanitize(
        "get_price_history", {"symbol": "X", "timeframe": "H1", "bars": []}
    )
    assert ok is False
    _, ok, _ = ToolResponseValidator.validate_and_sanitize(
        "get_price_history", {"symbol": "X", "timeframe": "H1", "bars": ["bad"]}
    )
    assert ok is False
    _, ok, _ = ToolResponseValidator.validate_and_sanitize(
        "get_price_history",
        {"symbol": "X", "timeframe": "H1", "bars": [{"open": True, "high": 1, "low": 1, "close": 1}]},
    )
    assert ok is False
    _, ok, _ = ToolResponseValidator.validate_and_sanitize(
        "get_price_history",
        {"symbol": "X", "timeframe": "H1", "bars": [{"open": "bad", "high": 1, "low": 1, "close": 1}]},
    )
    assert ok is False
    _, ok, _ = ToolResponseValidator.validate_and_sanitize(
        "get_price_history", {"symbol": "X", "timeframe": "H1", "bars": [{"open": -1, "high": 1, "low": 1, "close": 1}]}
    )
    assert ok is False
    _, ok, _ = ToolResponseValidator.validate_and_sanitize(
        "get_price_history", {"symbol": "X", "timeframe": "H1", "bars": [{"open": 1, "high": 1, "low": 2, "close": 1}]}
    )
    assert ok is False
    _, ok, _ = ToolResponseValidator.validate_and_sanitize(
        "get_price_history",
        {"symbol": "X", "timeframe": "H1", "bars": [{"open": 1.0, "high": 1.2, "low": 0.9, "close": 1.1}]},
    )
    assert ok is True

    # COT report custom validator
    _, ok, _ = ToolResponseValidator.validate_and_sanitize("get_cot_report", {"count": 0, "reports": "bad"})
    assert ok is False
    _, ok, _ = ToolResponseValidator.validate_and_sanitize("get_cot_report", {"count": 1, "reports": ["bad"]})
    assert ok is False
    out_nolev, ok, _ = ToolResponseValidator.validate_and_sanitize(
        "get_cot_report", {"count": 1, "reports": [{"market_code": "099741"}]}
    )
    assert ok is True and out_nolev["_validated"] is True
    _, ok, _ = ToolResponseValidator.validate_and_sanitize(
        "get_cot_report", {"count": 1, "reports": [{"leveraged_funds": {"long": -1, "short": 10}}]}
    )
    assert ok is False
    _, ok, _ = ToolResponseValidator.validate_and_sanitize(
        "get_cot_report", {"count": 1, "reports": [{"leveraged_funds": {"long": 600_000, "short": 500_000}}]}
    )
    assert ok is False
    _, ok, _ = ToolResponseValidator.validate_and_sanitize(
        "get_cot_report", {"count": 1, "reports": [{"leveraged_funds": {"long": 100, "short": 50}}]}
    )
    assert ok is True

    # FedWatch custom validator + unknown tool + build_error_context
    _, ok, _ = ToolResponseValidator.validate_and_sanitize("get_fedwatch_probabilities", {"meetings": []})
    assert ok is False
    _, ok, _ = ToolResponseValidator.validate_and_sanitize("get_fedwatch_probabilities", {"meetings": [{"rate": 4.25}]})
    assert ok is True
    monkeypatch_tmp = __import__("pytest").MonkeyPatch()
    try:
        monkeypatch_tmp.setitem(
            ToolResponseValidator.SANITY_CHECKS,
            "tmp_custom_missing",
            {"custom_validator": "nonexistent_validator"},
        )
        out_missing, ok_missing, _ = ToolResponseValidator.validate_and_sanitize("tmp_custom_missing", {})
        assert ok_missing is True and out_missing["_validated"] is True
        monkeypatch_tmp.setitem(
            ToolResponseValidator.SANITY_CHECKS,
            "tmp_non_dict_allow",
            {"allow_non_dict": True, "custom_validator": "nonexistent_validator"},
        )
        _, ok_non_dict, _ = ToolResponseValidator.validate_and_sanitize("tmp_non_dict_allow", [1, 2])
        assert ok_non_dict is False
    finally:
        monkeypatch_tmp.undo()
    _, ok, _ = ToolResponseValidator.validate_and_sanitize("unregistered_tool", {"ok": 1})
    assert ok is True
    ctx = ToolResponseValidator.build_error_context("get_vix", "out of range")
    assert "DATA QUALITY WARNING — get_vix" in ctx


@pytest.mark.asyncio
async def test_executor_dispatch_validator_contract_11_tools_and_fail_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify _executor_dispatch post-handler wiring across all 11 market tools, graceful unavail, & non-finite block."""
    from unittest.mock import AsyncMock

    from monika.application.analysis.tools.executor import ToolExecutor

    ex = ToolExecutor(session=None, settings={})
    ex.execution_handlers = None
    ex.position_handlers = None
    ex.macro_handlers = None
    ex.sentiment_handlers = None
    ex.technical_handlers = None

    valid_payloads: dict[str, object] = {
        "get_atr": {"symbol": "XAUUSD", "timeframe": "H4", "period": 14, "atr": 24.5, "atr_14": 24.5},
        "get_vix": {"latest": {"date": "2026-12-01", "close": 18.2}, "sentiment": "moderate", "history": []},
        "get_technical_indicators": {"symbol": "EURUSD", "timeframe": "H4", "indicators": {"RSI": 52.1}},
        "get_fundamental_brief": {"brief_id": 1, "generated_at": "2026-12-01T00:00:00+00:00"},
        "get_price_history": [{"time": "2026-12-01T00:00:00Z", "open": 1.1, "high": 1.2, "low": 1.0, "close": 1.15}],
        "get_cot_report": {"count": 1, "reports": [{"leveraged_funds": {"long": 1000, "short": 500}}]},
        "get_swing_points": {"symbol": "EURUSD", "timeframe": "H4", "swing_points": [{"type": "HIGH", "price": 1.11}]},
        "get_fedwatch_probabilities": {"count": 1, "meetings": [{"meeting_date": "2026-12-18"}]},
        "get_dxy": {
            "latest": {"date": "2026-12-01", "close": 104.2},
            "trend_5d": "strengthening",
            "staleness_note": None,
        },
        "get_treasury_yields": {"yields_by_tenor": {"10Y": [{"date": "2026-12-01", "yield_pct": 4.25}]}},
        "get_smc_zones": {"symbol": "XAUUSD", "timeframe": "H4", "order_blocks": [], "fvg_zones": []},
    }

    for tool_name, payload in valid_payloads.items():
        monkeypatch.setattr(ex, f"_tool_{tool_name}", AsyncMock(return_value=payload), raising=False)
        out = await ex.execute(tool_name, {"symbol": "EURUSD"})
        if isinstance(out, dict):
            assert out.get("_validated") is True, f"{tool_name} was not marked _validated"
        else:
            assert isinstance(out, list) and len(out) == 1

    # CSV string return on get_price_history passes cleanly
    monkeypatch.setattr(
        ex,
        "_tool_get_price_history",
        AsyncMock(return_value="time,O,H,L,C,V\n2026-12-01T00:00:00Z,1.1,1.2,1.0,1.15,10"),
        raising=False,
    )
    csv_out = await ex.execute("get_price_history", {"symbol": "EURUSD", "as_csv": True})
    assert "2026-12-01" in csv_out

    # Graceful unavailability preserves fallback_tool / status without overwriting payload
    monkeypatch.setattr(
        ex,
        "_tool_get_fedwatch_probabilities",
        AsyncMock(return_value={"count": 0, "meetings": [], "fallback_tool": "web_search"}),
        raising=False,
    )
    unavail = await ex.execute("get_fedwatch_probabilities", {})
    assert unavail["fallback_tool"] == "web_search" and "_data_quality_note" in unavail

    # Out-of-bounds VIX fails closed cleanly with DATA QUALITY WARNING
    monkeypatch.setattr(ex, "_tool_get_vix", AsyncMock(return_value={"latest": {"close": 999.0}}), raising=False)
    bad_vix = await ex.execute("get_vix", {})
    assert bad_vix["validation_failed"] is True and "DATA QUALITY WARNING" in bad_vix["data_quality_warning"]

    # Non-sanity-listed tool containing Inf fails closed via deep recursive check
    monkeypatch.setattr(
        ex, "_tool_calculate_position_size", AsyncMock(return_value={"lots": float("inf")}), raising=False
    )
    bad_inf = await ex.execute("calculate_position_size", {})
    assert bad_inf["validation_failed"] is True and "non-finite" in bad_inf["error"]
