# ==============================================================================
# File: domain/risk/evaluators/portfolio_sizing_helpers.py
# ==============================================================================

"""
Pure sizing, risk-unit, drawdown, and Decimal portfolio-heat helpers for RiskPortfolioChecks.
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
import math
from typing import Any, Awaitable, Callable, Sequence

from monika.domain.market.direction import try_normalize_direction
from monika.domain.market.instrument_identity import is_equity_cfd_symbol
from monika.domain.risk.position_sizing import SizingResult


def _parse_decimal_pos(val: object) -> tuple[float, Decimal] | None:
    """Parse strictly positive finite numeric/str input (excluding bool) as (float, Decimal)."""
    if isinstance(val, bool) or not isinstance(val, (int, float, Decimal, str)):
        return None
    try:
        f_val = float(val)
        d_val = Decimal(str(val))
    except InvalidOperation, TypeError, ValueError, OverflowError:
        return None
    if not math.isfinite(f_val) or f_val <= 0.0 or not d_val.is_finite() or d_val <= 0:
        return None
    return f_val, d_val


def _extract_first_finite_pos(obj: object, attrs: tuple[str, ...]) -> float | None:
    """Return first finite positive float attribute/key value (excluding bool) without `or` falsy traps."""
    for attr in attrs:
        raw = obj.get(attr) if isinstance(obj, dict) else getattr(obj, attr, None)
        val = finite_pos_float(raw)
        if val is not None:
            return val
    return None


def resolve_effective_equity(
    equity: float | None,
    is_paper_mode: bool,
    paper_initial_balance: float,
) -> float:
    """Resolve finite positive account equity with paper-initial-balance fallback."""
    eff_equity = 0.0
    if equity is not None and not isinstance(equity, bool):
        try:
            cand = float(equity)
            if math.isfinite(cand) and cand > 0:
                eff_equity = cand
        except TypeError, ValueError:
            eff_equity = 0.0
    if eff_equity <= 0 and is_paper_mode and not isinstance(paper_initial_balance, bool):
        try:
            pb_f = float(paper_initial_balance)
            if math.isfinite(pb_f) and pb_f > 0:
                eff_equity = pb_f
        except TypeError, ValueError:
            eff_equity = 0.0
    return eff_equity


def evaluate_verified_paper_drawdown_pnls(
    paper_trades: Sequence[dict[str, Any]],
    eff_equity: float,
    period_label: str,
) -> tuple[bool, float, str]:
    """Sum verified paper-trade PnL dollars fail-closed against unverified rows."""
    unverified = [t for t in paper_trades if t.get("accounting_status") not in ("ok", "not_filled")]
    if unverified:
        sample = unverified[0]
        return (
            False,
            0.0,
            (
                f"{period_label} drawdown unverifiable: {len(unverified)} closed paper trade(s) "
                f"{'this week' if period_label == 'Weekly' else 'today'} lack "
                f"a verified entry-time risk anchor (e.g. {sample.get('symbol')} id={sample.get('id')}, "
                f"status={sample.get('accounting_status')}). Refusing to trust unverified PnL."
            ),
        )
    verified = [t for t in paper_trades if t.get("accounting_status") == "ok"]
    total_profit = sum(eff_equity * (float(t.get("pnl_pct") or 0.0) / 100.0) for t in verified)
    return True, total_profit, ""


def finite_pos_float(val: object) -> float | None:
    """Return finite positive float for numeric inputs (excluding bool), else None."""
    if isinstance(val, bool) or not isinstance(val, (int, float, Decimal)):
        return None
    try:
        f_val = float(val)
    except TypeError, ValueError, OverflowError:
        return None
    return f_val if (math.isfinite(f_val) and f_val > 0.0) else None


def extract_open_lot(pos: object) -> float | None:
    """Extract finite positive lot/volume from an open position dict or object."""
    return _extract_first_finite_pos(pos, ("volume", "lot_size", "requested_lot", "executed_lots"))


def compute_risk_unit_for_position(
    sym_s: str,
    vol_val: float,
    *,
    base_risk_pct: float,
    max_lot: float,
    eff_eq: float,
    raw_pos: object | None = None,
    sz: SizingResult | None = None,
) -> float:
    """Compute normalized R-unit risk weight for a candidate or open position."""
    base_rp = finite_pos_float(base_risk_pct)
    eff_eq_ok = finite_pos_float(eff_eq)
    if base_rp is not None:
        if sz is not None:
            sz_rpct = finite_pos_float(getattr(sz, "risk_percent", None))
            if sz_rpct is not None:
                return max(0.05, sz_rpct / base_rp)
            sz_rusd = finite_pos_float(getattr(sz, "risk_amount_usd", None))
            if sz_rusd is not None and eff_eq_ok is not None:
                return max(0.05, (sz_rusd / eff_eq_ok * 100.0) / base_rp)
        if raw_pos is not None:
            p_rpct = _extract_first_finite_pos(raw_pos, ("initial_risk_pct", "risk_pct"))
            if p_rpct is not None:
                return max(0.05, p_rpct / base_rp)
            p_rusd = _extract_first_finite_pos(raw_pos, ("risk_amount_usd",))
            if p_rusd is not None and eff_eq_ok is not None:
                return max(0.05, (p_rusd / eff_eq_ok * 100.0) / base_rp)
    vol_ok = finite_pos_float(vol_val)
    if vol_ok is None:
        return 1.0
    if is_equity_cfd_symbol(sym_s):
        return max(0.05, min(1.0, vol_ok / 25.0))
    max_lot_ok = finite_pos_float(max_lot) or 1.0
    return vol_ok / max(max_lot_ok, 0.01)


def compute_risk_unit_from_open_position(
    sym_s: str,
    raw_pos: object,
    *,
    base_risk_pct: float,
    max_lot: float,
    eff_eq: float,
) -> float | None:
    """Compute normalized R-unit weight for an open position fail-closed on missing/invalid inputs."""
    base_rp = finite_pos_float(base_risk_pct)
    if base_rp is None:
        return None
    p_rpct = _extract_first_finite_pos(raw_pos, ("initial_risk_pct", "risk_pct"))
    if p_rpct is not None:
        return max(0.05, p_rpct / base_rp)
    p_rusd = _extract_first_finite_pos(raw_pos, ("risk_amount_usd",))
    eff_eq_ok = finite_pos_float(eff_eq)
    if p_rusd is not None and eff_eq_ok is not None:
        return max(0.05, (p_rusd / eff_eq_ok * 100.0) / base_rp)
    p_vol = extract_open_lot(raw_pos)
    if p_vol is None:
        return None
    return compute_risk_unit_for_position(
        sym_s,
        p_vol,
        base_risk_pct=base_rp,
        max_lot=max_lot,
        eff_eq=eff_eq,
        raw_pos=raw_pos,
    )


async def compute_open_position_heat_usd(
    pos: object,
    *,
    eff_equity: float,
    default_risk_pct: float,
    spec_resolver: Callable[[str], Awaitable[Any]],
) -> tuple[bool, float, str]:
    """Compute Decimal-exact USD stop-loss heat for one open position (fail-closed on invalid/missing data)."""
    pos_sym = pos.get("symbol") if isinstance(pos, dict) else getattr(pos, "symbol", None)
    if isinstance(pos_sym, bool):
        return False, 0.0, f"Portfolio heat unverifiable: invalid bool symbol={pos_sym!r} (fail-closed)"
    if not pos_sym:
        return True, 0.0, ""
    pos_sym_str = str(pos_sym)

    pos_entry = pos.get("entry_price") if isinstance(pos, dict) else getattr(pos, "entry_price", None)
    pos_vol: object = None
    for attr in ("volume", "lot_size", "requested_lot", "executed_lots"):
        cand = pos.get(attr) if isinstance(pos, dict) else getattr(pos, attr, None)
        if cand is not None:
            pos_vol = cand
            break

    if pos_entry is None or pos_vol is None:
        return (
            False,
            0.0,
            f"Portfolio heat unverifiable: open position {pos_sym_str} missing entry_price or volume (fail-closed)",
        )

    parsed_entry = _parse_decimal_pos(pos_entry)
    parsed_vol = _parse_decimal_pos(pos_vol)
    if parsed_entry is None or parsed_vol is None:
        return (
            False,
            0.0,
            (
                f"Portfolio heat unverifiable: open position {pos_sym_str} has invalid/non-positive "
                f"entry_price={pos_entry!r} or volume={pos_vol!r} (fail-closed)"
            ),
        )
    _, d_entry = parsed_entry
    _, d_pos_vol = parsed_vol

    raw_sl: object = None
    for sl_attr in ("sl", "stop_loss"):
        cand = pos.get(sl_attr) if isinstance(pos, dict) else getattr(pos, sl_attr, None)
        if cand is not None:
            raw_sl = cand
            break
    if raw_sl is None:
        return (
            False,
            0.0,
            f"Portfolio heat rejected: open position {pos_sym_str} has no stop loss (unbounded ruin risk, fail-closed)",
        )
    parsed_sl = _parse_decimal_pos(raw_sl)
    if parsed_sl is None:
        return (
            False,
            0.0,
            (
                f"Portfolio heat rejected: open position {pos_sym_str} has no stop loss "
                f"(invalid/non-positive stop_loss={raw_sl!r}, fail-closed)"
            ),
        )
    _, d_sl = parsed_sl

    pos_dir = pos.get("direction", "buy") if isinstance(pos, dict) else getattr(pos, "direction", None)
    pos_dir_norm = try_normalize_direction(pos_dir) if isinstance(pos_dir, str) else None
    if pos_dir_norm == "buy" and d_sl >= d_entry:
        return True, 0.0, f"{pos_sym_str}: $0 (breakeven)"
    if pos_dir_norm == "sell" and d_sl <= d_entry:
        return True, 0.0, f"{pos_sym_str}: $0 (breakeven)"

    spec = await spec_resolver(pos_sym_str)
    if spec is None:
        return (
            False,
            0.0,
            f"Portfolio heat unverifiable: missing instrument spec for {pos_sym_str} (fail-closed)",
        )
    parsed_pip_size = _parse_decimal_pos(getattr(spec, "pip_size", None))
    parsed_pip_val = _parse_decimal_pos(getattr(spec, "pip_value_per_lot", None))
    if parsed_pip_size is None or parsed_pip_val is None:
        return (
            False,
            0.0,
            f"Portfolio heat unverifiable: invalid instrument spec for {pos_sym_str} (fail-closed)",
        )
    _, d_pip_size = parsed_pip_size
    _, d_pip_val = parsed_pip_val

    try:
        d_sl_distance = abs(d_entry - d_sl)
        d_sl_distance_pips = d_sl_distance / d_pip_size
        d_heat = d_sl_distance_pips * d_pip_val * d_pos_vol
        heat_usd = float(d_heat)
    except InvalidOperation, ValueError, ZeroDivisionError, OverflowError:
        return (
            False,
            0.0,
            f"Portfolio heat unverifiable: arithmetic error computing SL risk for {pos_sym_str} (fail-closed)",
        )
    if not math.isfinite(heat_usd) or heat_usd < 0.0:
        return (
            False,
            0.0,
            f"Portfolio heat unverifiable: non-finite SL risk for {pos_sym_str} (fail-closed)",
        )
    return True, heat_usd, f"{pos_sym}: ~${heat_usd:.2f} (actual SL risk)"


__all__ = [
    "compute_open_position_heat_usd",
    "compute_risk_unit_for_position",
    "compute_risk_unit_from_open_position",
    "evaluate_verified_paper_drawdown_pnls",
    "extract_open_lot",
    "finite_pos_float",
    "resolve_effective_equity",
]
