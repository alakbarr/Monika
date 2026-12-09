# ==============================================================================
# File: core/serialization/safe_json.py
# Description: Centralized defensive JSON parsing, finite-number, and payload normalizers.
# ==============================================================================

"""
Defensive JSON parsing, finite-float sanitization, and payload coercion helpers.

Centralizes safe deserialization across repository, service, analysis, and dashboard
boundary layers without leaking raw JSON ``null`` or non-finite floats.
"""

from __future__ import annotations

import copy
from datetime import date
import math
from numbers import Real
from typing import Any, Dict, List, Optional

from monika.core.serialization import fast_json

__all__ = [
    "coerce_optional_str",
    "coerce_risk_event_list",
    "coerce_str_dict",
    "coerce_str_list",
    "finite_float_or_none",
    "normalize_brief_structured_dict",
    "safe_json_loads",
    "sanitize_nonfinite_nested",
]


def _default_copy(default: Any) -> Any:
    return copy.deepcopy(default) if isinstance(default, (dict, list)) else default


def finite_float_or_none(val: Any) -> Optional[float]:
    """Convert numeric or numeric-string input to finite float, or None on invalid/non-finite input."""
    if val is None or isinstance(val, bool):
        return None
    try:
        fv = float(val)
    except ValueError, TypeError:
        return None
    return fv if math.isfinite(fv) else None


def safe_json_loads(
    raw: Any,
    default: Any = None,
    *,
    expected_type: Optional[type] = None,
    fallback_raw_on_error: bool = False,
) -> Any:
    """
    Parse JSON strings/bytes or validate pre-parsed Python objects safely.

    Never returns ``None`` for typed defaults (for example, ``safe_json_loads("null", {})`` -> ``{}``),
    returns fresh copies of mutable defaults, and rejects values failing ``expected_type``.
    """
    target_type = (
        expected_type if expected_type is not None else (type(default) if isinstance(default, (dict, list)) else None)
    )
    if isinstance(raw, (str, bytes)):
        try:
            parsed = fast_json.loads(raw)
        except Exception:
            if fallback_raw_on_error and default is None:
                return raw
            return _default_copy(default)
    else:
        parsed = raw

    if parsed is None:
        return _default_copy(default)
    if target_type is not None and not isinstance(parsed, target_type):
        return _default_copy(default)
    return parsed


def coerce_str_list(raw: Any) -> List[str]:
    """Coerce string scalars or iterables into a list of stripped non-empty strings."""
    if isinstance(raw, str):
        s = raw.strip()
        return [s] if s else []
    if isinstance(raw, (list, tuple, set)):
        return [str(item).strip() for item in raw if item is not None and str(item).strip()]
    return []


def coerce_optional_str(raw: Any) -> Optional[str]:
    """Coerce scalar, date/datetime, list, or dict values into an optional string."""
    if raw is None:
        return None
    if isinstance(raw, str):
        return raw
    if isinstance(raw, date):
        return raw.isoformat()
    if isinstance(raw, list):
        parts = [str(item).strip() for item in raw if item is not None and str(item).strip()]
        return "\n".join(parts) if parts else None
    if isinstance(raw, dict):
        return fast_json.dumps(sanitize_nonfinite_nested(raw))
    return str(raw)


def coerce_str_dict(raw: Any) -> Dict[str, str]:
    """Coerce JSON string or mapping into ``Dict[str, str]``, unwrapping nested bias dicts."""
    parsed = safe_json_loads(raw, {}, expected_type=dict)
    out: Dict[str, str] = {}
    for key, val in parsed.items():
        if val is None:
            continue
        if isinstance(val, dict):
            extracted = val.get("directional_bias") or val.get("bias") or val.get("macro_bias")
            out[str(key)] = str(extracted) if extracted is not None else fast_json.dumps(sanitize_nonfinite_nested(val))
        else:
            s = str(val).strip()
            if s:
                out[str(key)] = s
    return out


def coerce_risk_event_list(raw: Any, fallback_events: Any = None) -> List[Dict[str, Any]]:
    """Normalize upcoming risk events (including None, single strings, or legacy ``risk_events``) to ``List[dict]``."""
    is_empty = raw is None or (isinstance(raw, (list, tuple, set)) and len(raw) == 0)
    source = fallback_events if (is_empty and fallback_events is not None) else raw
    if isinstance(source, str):
        s = source.strip()
        return [{"event": s}] if s else []
    if isinstance(source, dict):
        return [dict(source)]
    if not isinstance(source, (list, tuple, set)):
        return []
    out: List[Dict[str, Any]] = []
    for item in source:
        if item is None:
            continue
        if isinstance(item, dict):
            out.append(dict(item))
        elif isinstance(item, str):
            s = item.strip()
            if s:
                out.append({"event": s})
        else:
            out.append({"event": str(item)})
    return out


def sanitize_nonfinite_nested(val: Any) -> Any:
    """Recursively replace non-finite real floats (``float`` or NumPy floats) with ``None`` in nested structures."""
    if isinstance(val, Real) and not isinstance(val, (bool, int)):
        fv = float(val)
        return fv if math.isfinite(fv) else None
    if isinstance(val, dict):
        return {k: sanitize_nonfinite_nested(v) for k, v in val.items()}
    if isinstance(val, (list, tuple)):
        return [sanitize_nonfinite_nested(v) for v in val]
    return val


def normalize_brief_structured_dict(raw: Any) -> Optional[Dict[str, Any]]:
    """
    Parse and normalize ``FundamentalBrief.structured_json`` payloads into a canonical dict.

    Returns ``None`` when input is invalid/non-dict (e.g. JSON ``"null"`` or ``"[]"``)
    so optional schema containers never trigger ``model_attributes_type`` errors.
    """
    parsed = safe_json_loads(raw, None, expected_type=dict)
    if parsed is None:
        return None
    out = dict(parsed)
    out["key_upcoming_risks"] = coerce_risk_event_list(
        out.get("key_upcoming_risks"),
        fallback_events=out.get("risk_events"),
    )
    out["currency_bias"] = coerce_str_dict(out.get("currency_bias"))
    if "key_data_points_used" in out and out["key_data_points_used"] is not None:
        out["key_data_points_used"] = safe_json_loads(out["key_data_points_used"], None, expected_type=dict)
    for str_key in ("macro_narrative", "risk_sentiment", "yield_curve_regime", "systemic_liquidity_trend"):
        if str_key in out:
            out[str_key] = coerce_optional_str(out.get(str_key))
    if "confidence" in out:
        out["confidence"] = finite_float_or_none(out.get("confidence"))
    return sanitize_nonfinite_nested(out)
