"""Full statement and branch coverage tests for monika.core.validation."""

from __future__ import annotations

from datetime import UTC, date, datetime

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

    # Range check failures: bool, non-finite, out of bounds, missing key, valid
    _, ok, _ = ToolResponseValidator.validate_and_sanitize("get_atr", {"atr_14": True})
    assert ok is False
    _, ok, _ = ToolResponseValidator.validate_and_sanitize("get_atr", {"atr_14": float("nan")})
    assert ok is False
    _, ok, _ = ToolResponseValidator.validate_and_sanitize("get_atr", {"atr_14": 99999.0})
    assert ok is False
    _, ok, _ = ToolResponseValidator.validate_and_sanitize("get_atr", {})
    assert ok is False
    out, ok, _ = ToolResponseValidator.validate_and_sanitize("get_atr", {"atr_14": 1.2})
    assert ok is True and out["_validated"] is True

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

    # Price history custom validator all branches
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
    finally:
        monkeypatch_tmp.undo()
    _, ok, _ = ToolResponseValidator.validate_and_sanitize("unregistered_tool", {"ok": 1})
    assert ok is True
    ctx = ToolResponseValidator.build_error_context("get_vix", "out of range")
    assert "DATA QUALITY WARNING — get_vix" in ctx
