"""Fail-closed sanity & schema firewall for market and macro tool outputs."""

from __future__ import annotations

import csv
import io
import math
from typing import Any


class ToolResponseValidator:
    """Validate live market/macro tool responses against expected schemas and physical bounds."""

    SANITY_CHECKS: dict[str, dict[str, Any]] = {
        "get_atr": {
            "path": ["atr_14"],
            "strictly_positive": True,
            "allow_value_dict": True,
            "error_msg": "ATR_14 value must be positive and finite",
        },
        "get_vix": {
            "path": ["latest", "close"],
            "min_value": 5.0,
            "max_value": 200.0,
            "error_msg": "VIX value out of valid range (5-200)",
        },
        "get_technical_indicators": {
            "required_keys": ["indicators", "symbol", "timeframe"],
            "forbidden_stale": True,
            "stale_keys": ("staleness_warning", "staleness_note"),
        },
        "get_fundamental_brief": {
            "required_key_sets": (
                ("brief_id", "generated_at"),
                ("currency_bias", "confidence", "risk_sentiment", "macro_narrative"),
            ),
            "forbidden_stale": True,
            "stale_keys": ("staleness_warning",),
        },
        "get_price_history": {
            "allow_non_dict": True,
            "custom_validator": "validate_price_history",
        },
        "get_cot_report": {
            "required_keys": ["count", "reports"],
            "custom_validator": "validate_cot_report",
        },
        "get_swing_points": {
            "required_key_sets": (
                ("swing_points",),
                ("swing_highs", "swing_lows"),
            ),
            "custom_validator": "validate_swing_points",
        },
        "get_fedwatch_probabilities": {
            "required_keys": ["meetings"],
            "custom_validator": "validate_fedwatch",
        },
        "get_dxy": {
            "required_keys": ["latest", "trend_5d"],
            "path": ["latest", "close"],
            "min_value": 60.0,
            "max_value": 150.0,
            "forbidden_stale": True,
            "stale_keys": ("staleness_warning", "staleness_note"),
            "error_msg": "DXY value out of valid range (60-150)",
        },
        "get_treasury_yields": {
            "required_keys": ["yields_by_tenor"],
            "forbidden_stale": True,
            "stale_keys": ("staleness_warning", "staleness_note"),
        },
        "get_smc_zones": {
            "required_keys": ["order_blocks", "fvg_zones"],
            "custom_validator": "validate_smc_zones",
        },
    }

    @classmethod
    def find_non_finite_path(cls, value: Any, prefix: str = "$") -> str | None:
        """Recursively scan dicts/sequences for NaN or +/-Inf floats, returning first offending path."""
        if isinstance(value, bool):
            return None
        if isinstance(value, float):
            return prefix if not math.isfinite(value) else None
        if isinstance(value, dict):
            for k, v in value.items():
                hit = cls.find_non_finite_path(v, f"{prefix}.{k}")
                if hit is not None:
                    return hit
            return None
        if isinstance(value, (list, tuple)):
            for idx, item in enumerate(value):
                hit = cls.find_non_finite_path(item, f"{prefix}[{idx}]")
                if hit is not None:
                    return hit
        return None

    @classmethod
    def _parse_positive_finite(cls, raw_val: Any, label: str) -> tuple[float | None, str]:
        if raw_val is None or isinstance(raw_val, bool):
            return None, f"{label} missing or invalid={raw_val!r}"
        try:
            parsed = float(raw_val)
        except TypeError, ValueError:
            return None, f"{label} non-numeric={raw_val!r}"
        if not math.isfinite(parsed) or parsed <= 0.0:
            return None, f"{label} non-finite or non-positive={parsed}"
        return parsed, ""

    @classmethod
    def _check_required_keys(cls, tool_name: str, result: dict[str, Any], checks: dict[str, Any]) -> str | None:
        key_sets = checks.get("required_key_sets")
        if key_sets:
            for key_set in key_sets:
                if all(k in result for k in key_set):
                    return None
            return f"Tool {tool_name} missing: {list(key_sets[0])}"
        required = checks.get("required_keys", [])
        missing = [k for k in required if k not in result]
        if missing:
            return f"Tool {tool_name} missing: {missing}"
        return None

    @classmethod
    def _check_numeric_path(cls, tool_name: str, result: dict[str, Any], checks: dict[str, Any]) -> str | None:
        path = checks.get("path")
        if not path:
            return None
        try:
            curr: Any = result
            for key in path:
                curr = curr[key]
            if checks.get("allow_value_dict") and isinstance(curr, dict) and "value" in curr:
                curr = curr["value"]
            if isinstance(curr, bool) or not isinstance(curr, (int, float, str)):
                raise TypeError(f"unsupported numeric type {type(curr).__name__}")
            numeric_val = float(curr)
        except (KeyError, TypeError, ValueError) as exc:
            return f"{tool_name} invalid or missing numeric field {path}: {exc}"

        if not math.isfinite(numeric_val):
            return f"{tool_name} value {numeric_val} at {path} is non-finite"
        if checks.get("strictly_positive") and numeric_val <= 0.0:
            return f"{tool_name} value {numeric_val} at {path} must be > 0"
        min_v = checks.get("min_value", float("-inf"))
        max_v = checks.get("max_value", float("inf"))
        if not (min_v <= numeric_val <= max_v):
            return f"{tool_name} value {numeric_val} outside valid range [{min_v}, {max_v}]"
        return None

    @classmethod
    def _check_staleness(cls, tool_name: str, result: dict[str, Any], checks: dict[str, Any]) -> str | None:
        if not checks.get("forbidden_stale"):
            return None
        for key in checks.get("stale_keys", ("staleness_warning",)):
            raw_msg = result.get(key)
            if not raw_msg:
                continue
            upper_msg = str(raw_msg).upper()
            if "STALE DATA" in upper_msg or "CRITICAL:" in upper_msg:
                return f"Tool {tool_name} returned stale data: {str(raw_msg)[:100]}"
        return None

    @classmethod
    def validate_and_sanitize(cls, tool_name: str, result: Any) -> tuple[Any, bool, str]:
        """Validate tool response shape, finite numeric integrity, and sanity bounds."""
        checks = cls.SANITY_CHECKS.get(tool_name, {})

        if not isinstance(result, dict):
            if checks.get("allow_non_dict"):
                custom_name = checks.get("custom_validator")
                validator_fn = getattr(cls, f"_{custom_name}", None) if custom_name else None
                if validator_fn:
                    ok, msg = validator_fn(result)
                    if not ok:
                        return result, False, f"{tool_name}: {msg}"
                    return result, True, ""
            return result, False, f"Tool {tool_name} returned non-dict: {type(result)}"

        if "error" in result:
            return result, False, f"Tool {tool_name} error: {result['error']}"

        req_err = cls._check_required_keys(tool_name, result, checks)
        if req_err:
            return result, False, req_err

        num_err = cls._check_numeric_path(tool_name, result, checks)
        if num_err:
            return result, False, num_err

        stale_err = cls._check_staleness(tool_name, result, checks)
        if stale_err:
            return result, False, stale_err

        non_finite = cls.find_non_finite_path(result)
        if non_finite is not None:
            return result, False, f"{tool_name} contains non-finite value at {non_finite}"

        custom_name = checks.get("custom_validator")
        if custom_name:
            validator_fn = getattr(cls, f"_{custom_name}", None)
            if validator_fn:
                ok, msg = validator_fn(result)
                if not ok:
                    return result, False, f"{tool_name}: {msg}"

        result["_validated"] = True
        return result, True, ""

    @classmethod
    def _validate_ohlc_bars(cls, bars: list[Any]) -> tuple[bool, str]:
        if not bars:
            return False, "Price history returned empty bars list"
        for bar in bars[-5:]:
            if not isinstance(bar, dict):
                return False, f"Price bar is not a dict: {type(bar).__name__}"
            parsed_ohlc: dict[str, float] = {}
            for field in ("open", "high", "low", "close"):
                val, err = cls._parse_positive_finite(bar.get(field), f"Price bar {field}")
                if err or val is None:
                    return False, err
                parsed_ohlc[field] = val
            if parsed_ohlc["high"] < parsed_ohlc["low"]:
                return False, f"Price bar has high < low: {bar}"
        return True, ""

    @classmethod
    def _validate_price_history(cls, result: Any) -> tuple[bool, str]:
        if isinstance(result, dict):
            if "bars" not in result:
                return False, "Price history dict missing 'bars' key"
            bars = result.get("bars")
            if not isinstance(bars, list):
                return False, "Price history 'bars' is not a list"
            return cls._validate_ohlc_bars(bars)

        if isinstance(result, list):
            return cls._validate_ohlc_bars(result)

        if isinstance(result, str):
            text = result.strip()
            if not text:
                return False, "Price history CSV is empty"
            rows = list(csv.reader(io.StringIO(text)))
            if len(rows) < 2:
                return False, "Price history CSV has no data rows"
            bars_from_csv: list[dict[str, Any]] = []
            for row in rows[1:]:
                if len(row) < 5:
                    return False, "Price history CSV row has fewer than 5 columns"
                bars_from_csv.append({"open": row[1], "high": row[2], "low": row[3], "close": row[4]})
            return cls._validate_ohlc_bars(bars_from_csv)

        return False, f"Price history returned unsupported type: {type(result).__name__}"

    @classmethod
    def _validate_cot_report(cls, result: dict[str, Any]) -> tuple[bool, str]:
        reports = result.get("reports", [])
        if not isinstance(reports, list):
            return False, "COT reports is not a list"
        for report in reports:
            if not isinstance(report, dict):
                return False, "COT report entry is not a dict"
            lev = report.get("leveraged_funds")
            if not isinstance(lev, dict):
                continue
            lev_long = lev.get("long", 0)
            lev_short = lev.get("short", 0)
            if lev_long < 0 or lev_short < 0:
                return False, f"COT data has negative positions: {report}"
            if lev_long + lev_short > 1_000_000:
                return False, "COT data has implausible position sizes"
        return True, ""

    @classmethod
    def _validate_swing_points(cls, result: dict[str, Any]) -> tuple[bool, str]:
        pts = result.get("swing_points")
        if pts is None:
            return True, ""
        if not isinstance(pts, list):
            return False, "swing_points must be a list"
        for pt in pts[-10:]:
            if not isinstance(pt, dict):
                return False, "swing point item must be a dict"
            _, err = cls._parse_positive_finite(pt.get("price"), "swing_point price")
            if err:
                return False, err
        return True, ""

    @classmethod
    def _validate_smc_zones(cls, result: dict[str, Any]) -> tuple[bool, str]:
        for key in ("order_blocks", "fvg_zones"):
            if not isinstance(result.get(key), list):
                return False, f"{key} must be a list"
        return True, ""

    @classmethod
    def _validate_fedwatch(cls, result: dict[str, Any]) -> tuple[bool, str]:
        if not result.get("meetings"):
            return False, "FedWatch returned empty meetings list"
        return True, ""

    @classmethod
    def build_error_context(cls, tool_name: str, error_msg: str) -> str:
        """Build fail-closed DATA QUALITY WARNING prompt block for invalid tool outputs."""
        return (
            f"\n[DATA QUALITY WARNING — {tool_name}]\n"
            f"Issue: {error_msg}\n"
            f"MANDATORY: Do NOT use this data for trading decisions this cycle.\n"
            f"If this tool was critical for your decision: submit WAIT.\n"
        )
