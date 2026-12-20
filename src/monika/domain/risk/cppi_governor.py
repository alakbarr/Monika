"""Pure linear Decimal CPPI drawdown sizing governor & deposit-invariant NAV watermark engine."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, localcontext
import json
import math
from typing import Any

_ZERO = Decimal("0")
_ONE = Decimal("1")
_HUNDRED = Decimal("100")
MAX_SANE_EQUITY = Decimal("1000000000000")
DEAL_TYPE_BALANCE = 2


def cppi_nav_state_key(is_paper: bool) -> str:
    """Return canonical SystemConfig key for paper or live CPPI NAV state."""
    return "cppi_nav_state_paper_v1" if is_paper else "cppi_nav_state_live_v1"


@dataclass(frozen=True, slots=True)
class CppiDecision:
    """Immutable CPPI sizing evaluation outcome."""

    multiplier: Decimal
    drawdown_frac: Decimal
    friday_capped: bool
    reason: str
    nav: Decimal | None = None
    hwm_nav: Decimal | None = None

    def to_metadata(self) -> dict[str, Any]:
        return {
            "multiplier": float(self.multiplier),
            "drawdown_pct": float((self.drawdown_frac * _HUNDRED).quantize(Decimal("0.0001"))),
            "friday_capped": self.friday_capped,
            "reason": self.reason,
            "nav": float(self.nav) if self.nav is not None else None,
            "hwm_nav": float(self.hwm_nav) if self.hwm_nav is not None else None,
        }


def _to_finite_decimal(raw: Any) -> Decimal | None:
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, float) and not math.isfinite(raw):
        return None
    try:
        dec = raw if isinstance(raw, Decimal) else Decimal(str(raw))
    except InvalidOperation, ValueError:
        return None
    return dec if dec.is_finite() else None


def _clamp_decimal(val: Decimal, lo: Decimal, hi: Decimal) -> Decimal:
    if val < lo:
        return lo
    if val > hi:
        return hi
    return val


def _apply_friday_cap(
    mult: Decimal,
    *,
    utc_now: datetime | None,
    friday_cap_all_day: bool,
    friday_max_mult: Decimal,
    min_mult: Decimal,
) -> tuple[Decimal, bool]:
    if not friday_cap_all_day or utc_now is None:
        return mult, False
    dt_utc = utc_now if utc_now.tzinfo is not None else utc_now.replace(tzinfo=timezone.utc)
    if dt_utc.weekday() >= 4:
        capped = min(mult, max(min_mult, friday_max_mult))
        return capped, capped < mult or dt_utc.weekday() >= 4
    return mult, False


def evaluate_linear_cppi_multiplier(
    *,
    current_equity: Any,
    hwm_equity: Any,
    utc_now: datetime | None = None,
    dd_floor_pct: Any = Decimal("14.0"),
    min_multiplier: Any = Decimal("0.30"),
    max_boost_multiplier: Any = Decimal("1.40"),
    friday_cap_all_day: bool = True,
    friday_max_multiplier: Any = Decimal("1.00"),
    stale_mtm_fallback_multiplier: Any = Decimal("0.50"),
    nav_units: Any = Decimal("1"),
) -> CppiDecision:
    """Evaluate exact linear Decimal CPPI multiplier with all-day Friday/weekend cap (fail-closed)."""
    with localcontext() as ctx:
        ctx.prec = 28
        try:
            floor_pct = _to_finite_decimal(dd_floor_pct)
            min_m = _to_finite_decimal(min_multiplier)
            max_m = _to_finite_decimal(max_boost_multiplier)
            fri_m = _to_finite_decimal(friday_max_multiplier)
            fb_m = _to_finite_decimal(stale_mtm_fallback_multiplier)
            if (
                floor_pct is None
                or floor_pct <= _ZERO
                or min_m is None
                or min_m <= _ZERO
                or max_m is None
                or max_m < min_m
                or fri_m is None
                or fri_m <= _ZERO
                or fb_m is None
                or fb_m <= _ZERO
            ):
                safe_fb = Decimal("0.50")
                capped_fb, fri_flag = _apply_friday_cap(
                    safe_fb,
                    utc_now=utc_now,
                    friday_cap_all_day=friday_cap_all_day,
                    friday_max_mult=Decimal("1.00"),
                    min_mult=Decimal("0.30"),
                )
                return CppiDecision(capped_fb, _ZERO, fri_flag, "invalid_config_fail_closed")

            eq_dec = _to_finite_decimal(current_equity)
            hwm_dec = _to_finite_decimal(hwm_equity)
            units_dec = _to_finite_decimal(nav_units)
            if (
                eq_dec is None
                or hwm_dec is None
                or units_dec is None
                or eq_dec <= _ZERO
                or hwm_dec <= _ZERO
                or units_dec <= _ZERO
                or eq_dec > MAX_SANE_EQUITY
                or hwm_dec > MAX_SANE_EQUITY
            ):
                safe_fb = _clamp_decimal(fb_m, min_m, max_m)
                capped_fb, fri_flag = _apply_friday_cap(
                    safe_fb,
                    utc_now=utc_now,
                    friday_cap_all_day=friday_cap_all_day,
                    friday_max_mult=fri_m,
                    min_mult=min_m,
                )
                return CppiDecision(capped_fb, _ZERO, fri_flag, "invalid_equity_fail_closed")

            cur_nav = eq_dec / units_dec
            eff_hwm = max(hwm_dec, cur_nav)
            if eff_hwm <= _ZERO:
                safe_fb = _clamp_decimal(fb_m, min_m, max_m)
                return CppiDecision(safe_fb, _ZERO, False, "non_positive_hwm_fail_closed")

            dd_frac = max(_ZERO, (eff_hwm - cur_nav) / eff_hwm)
            floor_frac = floor_pct / _HUNDRED
            raw_mult = max_m * (_ONE - (dd_frac / floor_frac))
            clamped = _clamp_decimal(raw_mult, min_m, max_m)
            final_mult, fri_flag = _apply_friday_cap(
                clamped,
                utc_now=utc_now,
                friday_cap_all_day=friday_cap_all_day,
                friday_max_mult=fri_m,
                min_mult=min_m,
            )
            reason = "friday_all_day_cap" if fri_flag else ("cppi_boost" if final_mult > _ONE else "cppi_defensive")
            return CppiDecision(
                multiplier=final_mult.quantize(Decimal("0.0001")),
                drawdown_frac=dd_frac.quantize(Decimal("0.000001")),
                friday_capped=fri_flag,
                reason=reason,
                nav=cur_nav.quantize(Decimal("0.000001")),
                hwm_nav=eff_hwm.quantize(Decimal("0.000001")),
            )
        except InvalidOperation, ArithmeticError:
            return CppiDecision(Decimal("0.50"), _ZERO, False, "arithmetic_fail_closed")


def compute_live_balance_flow_from_deals(
    deals: Sequence[Any] | None,
    last_balance_deal_ticket: int = 0,
) -> tuple[Decimal, int]:
    """Sum verified MT5 DEAL_TYPE_BALANCE (type=2) cash flows strictly newer than watermark ticket."""
    if not deals:
        return _ZERO, int(last_balance_deal_ticket)
    with localcontext() as ctx:
        ctx.prec = 28
        net_flow = _ZERO
        max_ticket = int(last_balance_deal_ticket)
        for deal in deals:
            if isinstance(deal, Mapping):
                d_type = deal.get("type")
                d_ticket = deal.get("ticket")
                d_profit = deal.get("profit")
            else:
                d_type = getattr(deal, "type", None)
                d_ticket = getattr(deal, "ticket", None)
                d_profit = getattr(deal, "profit", None)
            if d_type != DEAL_TYPE_BALANCE or d_ticket is None:
                continue
            try:
                ticket_int = int(d_ticket)
            except TypeError, ValueError:
                continue
            if ticket_int <= last_balance_deal_ticket:
                continue
            flow_dec = _to_finite_decimal(d_profit)
            if flow_dec is None:
                continue
            net_flow += flow_dec
            if ticket_int > max_ticket:
                max_ticket = ticket_int
        return net_flow, max_ticket


def parse_cppi_nav_state(raw_json: Any) -> dict[str, Any] | None:
    """Parse persisted CPPI NAV state JSON safely (returns None on missing/corrupt data)."""
    if isinstance(raw_json, Mapping):
        parsed: Any = dict(raw_json)
    elif isinstance(raw_json, str) and raw_json.strip():
        try:
            parsed = json.loads(raw_json)
        except ValueError:
            return None
    else:
        return None
    if not isinstance(parsed, dict):
        return None
    units = _to_finite_decimal(parsed.get("units"))
    hwm_nav = _to_finite_decimal(parsed.get("hwm_nav"))
    if units is None or hwm_nav is None or units <= _ZERO or hwm_nav <= _ZERO:
        return None
    return {
        "units": str(units),
        "hwm_nav": str(hwm_nav),
        "last_nav": str(_to_finite_decimal(parsed.get("last_nav")) or hwm_nav),
        "last_equity": str(_to_finite_decimal(parsed.get("last_equity")) or (hwm_nav * units)),
        "last_balance_deal_ticket": int(parsed.get("last_balance_deal_ticket") or 0),
        "updated_at": str(parsed.get("updated_at") or ""),
    }


def advance_nav_state(
    prev_state: Mapping[str, Any] | None,
    *,
    current_equity: Any,
    net_balance_flow_usd: Any = _ZERO,
    last_balance_deal_ticket: int = 0,
    updated_at: datetime | None = None,
) -> dict[str, Any] | None:
    """Compute deposit/withdrawal-invariant NAV watermark transition (pure Decimal, fail-closed)."""
    with localcontext() as ctx:
        ctx.prec = 28
        eq_dec = _to_finite_decimal(current_equity)
        flow_dec = _to_finite_decimal(net_balance_flow_usd)
        if eq_dec is None or eq_dec <= _ZERO or eq_dec > MAX_SANE_EQUITY or flow_dec is None:
            return None

        parsed = parse_cppi_nav_state(prev_state)
        ts_iso = (
            (updated_at if updated_at.tzinfo is not None else updated_at.replace(tzinfo=timezone.utc)).isoformat()
            if updated_at is not None
            else ""
        )
        if parsed is None:
            return {
                "units": "1",
                "hwm_nav": str(eq_dec.quantize(Decimal("0.000001"))),
                "last_nav": str(eq_dec.quantize(Decimal("0.000001"))),
                "last_equity": str(eq_dec.quantize(Decimal("0.000001"))),
                "last_balance_deal_ticket": int(last_balance_deal_ticket),
                "updated_at": ts_iso,
            }

        prev_units = _to_finite_decimal(parsed["units"]) or _ONE
        prev_hwm = _to_finite_decimal(parsed["hwm_nav"]) or eq_dec
        prev_nav = _to_finite_decimal(parsed["last_nav"]) or prev_hwm
        prev_ticket = int(parsed.get("last_balance_deal_ticket", 0))

        # Deposit/withdrawal invariant unit adjustment:
        # Equity before cash flow is (eq_dec - flow_dec); use pre-flow NAV if positive else prev_nav.
        new_units = prev_units
        if flow_dec != _ZERO:
            pre_flow_eq = eq_dec - flow_dec
            ref_nav = (pre_flow_eq / prev_units) if pre_flow_eq > _ZERO else prev_nav
            if ref_nav > _ZERO:
                candidate_units = prev_units + (flow_dec / ref_nav)
                if candidate_units > _ZERO:
                    new_units = candidate_units

        cur_nav = eq_dec / new_units
        new_hwm = max(prev_hwm, cur_nav)
        return {
            "units": str(new_units.quantize(Decimal("0.00000001"))),
            "hwm_nav": str(new_hwm.quantize(Decimal("0.000001"))),
            "last_nav": str(cur_nav.quantize(Decimal("0.000001"))),
            "last_equity": str(eq_dec.quantize(Decimal("0.000001"))),
            "last_balance_deal_ticket": max(prev_ticket, int(last_balance_deal_ticket)),
            "updated_at": ts_iso,
        }


__all__ = [
    "DEAL_TYPE_BALANCE",
    "MAX_SANE_EQUITY",
    "CppiDecision",
    "advance_nav_state",
    "compute_live_balance_flow_from_deals",
    "cppi_nav_state_key",
    "evaluate_linear_cppi_multiplier",
    "parse_cppi_nav_state",
]
