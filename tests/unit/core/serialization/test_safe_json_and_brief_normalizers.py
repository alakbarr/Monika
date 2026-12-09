# ==============================================================================
# File: tests/unit/core/serialization/test_safe_json_and_brief_normalizers.py
# ==============================================================================

"""Unit and property-based tests for centralized defensive JSON and brief normalizers."""

from __future__ import annotations

from datetime import date, datetime, timezone
import math

from hypothesis import given, strategies as st
import numpy as np

from monika.core.serialization.safe_json import (
    coerce_optional_str,
    coerce_risk_event_list,
    coerce_str_dict,
    coerce_str_list,
    finite_float_or_none,
    normalize_brief_structured_dict,
    safe_json_loads,
    sanitize_nonfinite_nested,
)


def test_finite_float_or_none_edges() -> None:
    """Reject None/bool/non-numeric/non-finite inputs and accept finite numbers/strings."""
    assert finite_float_or_none(None) is None
    assert finite_float_or_none(True) is None
    assert finite_float_or_none(False) is None
    assert finite_float_or_none("not-a-float") is None
    assert finite_float_or_none(object()) is None
    assert finite_float_or_none(float("nan")) is None
    assert finite_float_or_none(float("inf")) is None
    assert finite_float_or_none(np.float32("nan")) is None
    assert finite_float_or_none(np.float64("-inf")) is None
    assert finite_float_or_none("4.25") == 4.25
    assert finite_float_or_none(3) == 3.0
    assert finite_float_or_none(np.float32(1.5)) == 1.5


def test_safe_json_loads_type_safety_and_copy() -> None:
    """Verify JSON null, wrong type, parse errors, mutable default cloning, and fallback_raw_on_error."""
    default_dict = {"nested": [1]}
    res1 = safe_json_loads("null", default_dict)
    res2 = safe_json_loads(None, default_dict)
    assert res1 == {"nested": [1]} and res2 == {"nested": [1]}
    assert res1 is not default_dict and res1["nested"] is not default_dict["nested"]

    assert safe_json_loads("[]", {}, expected_type=dict) == {}
    assert safe_json_loads(b'{"a": 2}', {}, expected_type=dict) == {"a": 2}
    assert safe_json_loads([1, 2], [], expected_type=list) == [1, 2]
    assert safe_json_loads(123, {}) == {}
    assert safe_json_loads("{bad", {}) == {}
    assert safe_json_loads("{bad", None, fallback_raw_on_error=True) == "{bad"
    assert safe_json_loads("plain", "fallback", fallback_raw_on_error=True) == "fallback"
    assert safe_json_loads("null", None) is None
    assert safe_json_loads("123", None) == 123


def test_coerce_str_list_and_optional_str_and_str_dict() -> None:
    """Verify string, list, dict, date, and scalar coercion across malformed inputs."""
    assert coerce_str_list(None) == []
    assert coerce_str_list("   ") == []
    assert coerce_str_list("get_vix") == ["get_vix"]
    assert coerce_str_list(("a", None, "  ", "b")) == ["a", "b"]
    assert coerce_str_list(123) == []

    dt_val = datetime(2026, 12, 9, 10, 0, tzinfo=timezone.utc)
    d_val = date(2026, 12, 9)
    assert coerce_optional_str(None) is None
    assert coerce_optional_str("ok") == "ok"
    assert coerce_optional_str(dt_val) == dt_val.isoformat()
    assert coerce_optional_str(d_val) == "2026-12-09"
    assert coerce_optional_str(["line1", None, " ", "line2"]) == "line1\nline2"
    assert coerce_optional_str([None, "  "]) is None
    assert coerce_optional_str({"k": float("nan"), "v": 1}) == '{"k":null,"v":1}'
    assert coerce_optional_str(42) == "42"

    assert coerce_str_dict("null") == {}
    assert coerce_str_dict(
        {
            "USD": {"directional_bias": "bullish"},
            "EUR": {"bias": "bearish"},
            "GBP": {"macro_bias": "neutral"},
            "JPY": {"other": float("nan")},
            "AUD": None,
            "XAU": "   ",
            "CAD": " bullish ",
        }
    ) == {
        "USD": "bullish",
        "EUR": "bearish",
        "GBP": "neutral",
        "JPY": '{"other":null}',
        "CAD": "bullish",
    }


def test_coerce_risk_event_list_and_normalize_brief() -> None:
    """Verify legacy risk_events fallback, heterogeneous list items, and non-dict brief rejection."""
    assert coerce_risk_event_list(None, None) == []
    assert coerce_risk_event_list([], "  ") == []
    assert coerce_risk_event_list(None, "CPI tomorrow") == [{"event": "CPI tomorrow"}]
    assert coerce_risk_event_list({"event": "NFP"}) == [{"event": "NFP"}]
    assert coerce_risk_event_list("   ") == []
    assert coerce_risk_event_list(123) == []
    assert coerce_risk_event_list([None, {"event": "FOMC"}, "BoJ", " ", 99]) == [
        {"event": "FOMC"},
        {"event": "BoJ"},
        {"event": "99"},
    ]

    assert normalize_brief_structured_dict("null") is None
    assert normalize_brief_structured_dict("[]") is None
    assert normalize_brief_structured_dict("{bad") is None
    norm = normalize_brief_structured_dict(
        {
            "macro_narrative": ["Bullet 1", "Bullet 2"],
            "currency_bias": None,
            "key_upcoming_risks": None,
            "risk_events": [{"event": "ECB"}],
            "key_data_points_used": [],
            "confidence": float("nan"),
        }
    )
    assert norm is not None
    assert norm["macro_narrative"] == "Bullet 1\nBullet 2"
    assert norm["currency_bias"] == {}
    assert norm["key_upcoming_risks"] == [{"event": "ECB"}]
    assert norm["key_data_points_used"] is None
    assert norm["confidence"] is None

    norm_empty = normalize_brief_structured_dict({})
    assert norm_empty == {"key_upcoming_risks": [], "currency_bias": {}}

    norm_nested = sanitize_nonfinite_nested(({"x": float("inf"), "b": True, "i": 7, "s": "a"}, [np.float32("nan")]))
    assert norm_nested == [{"x": None, "b": True, "i": 7, "s": "a"}, [None]]


@given(
    val=st.one_of(
        st.none(),
        st.booleans(),
        st.floats(allow_nan=True, allow_infinity=True),
        st.text(),
    )
)
def test_property_finite_float_never_returns_nonfinite(val: object) -> None:
    """Property invariant: finite_float_or_none never returns NaN or Inf."""
    out = finite_float_or_none(val)
    assert out is None or math.isfinite(out)
