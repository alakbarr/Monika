# ==============================================================================
# File: domain/risk/evaluators/portfolio_sizing_helpers.py
# ==============================================================================

"""
Pure sizing, risk-unit, drawdown, and Decimal portfolio-heat helpers for RiskPortfolioChecks.
"""

from __future__ import annotations

import math
from decimal import Decimal
from typing import Any, Awaitable, Callable, Sequence

from monika.domain.market.instrument_identity import is_equity_cfd_symbol
from monika.domain.risk.position_sizing import SizingResult


def resolve_effective_equity(
    equity: float | None,
    is_paper_mode: bool,
    paper_initial_balance: float,
) -> float:
    """Resolve finite positive account equity with paper-initial-balance fallback."""
    eff_equity = 0.0
    if equity is not None:
        try:
            cand = float(equity)
            if math.isfinite(cand) and cand > 0:
                eff_equity = cand
        except TypeError, ValueError:
            eff_equity = 0.0
    if eff_equity <= 0 and is_paper_mode:
        if math.isfinite(paper_initial_balance) and paper_initial_balance > 0:
            eff_equity = paper_initial_balance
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
    f_val = float(val)
    return f_val if (math.isfinite(f_val) and f_val > 0.0) else None


def extract_open_lot(pos: object) -> float | None:
    """Extract finite positive lot/volume from an open position dict or object."""
    for attr in ("volume", "lot_size", "requested_lot", "executed_lots"):
        raw = pos.get(attr) if isinstance(pos, dict) else getattr(pos, attr, None)
        val = finite_pos_float(raw)
        if val is not None:
            return val
    return None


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
    if sz is not None:
        sz_rpct = finite_pos_float(getattr(sz, "risk_percent", None))
        if sz_rpct is not None:
            return max(0.05, sz_rpct / base_risk_pct)
        sz_rusd = finite_pos_float(getattr(sz, "risk_amount_usd", None))
        if sz_rusd is not None and eff_eq > 0:
            return max(0.05, (sz_rusd / eff_eq * 100.0) / base_risk_pct)
    if raw_pos is not None:
        p_rpct = finite_pos_float(
            getattr(raw_pos, "initial_risk_pct", None)
            or getattr(raw_pos, "risk_pct", None)
            or (raw_pos.get("risk_pct") if isinstance(raw_pos, dict) else None)
        )
        if p_rpct is not None:
            return max(0.05, p_rpct / base_risk_pct)
        p_rusd = finite_pos_float(
            getattr(raw_pos, "risk_amount_usd", None)
            or (raw_pos.get("risk_amount_usd") if isinstance(raw_pos, dict) else None)
        )
        if p_rusd is not None and eff_eq > 0:
            return max(0.05, (p_rusd / eff_eq * 100.0) / base_risk_pct)
    if is_equity_cfd_symbol(sym_s):
        return max(0.05, min(1.0, vol_val / 25.0))
    return vol_val / max(max_lot, 0.01)


def compute_risk_unit_from_open_position(
    sym_s: str,
    raw_pos: object,
    *,
    base_risk_pct: float,
    max_lot: float,
    eff_eq: float,
) -> float | None:
    """Compute normalized R-unit weight for an open position fail-closed on missing volume."""
    p_rpct = finite_pos_float(
        getattr(raw_pos, "initial_risk_pct", None)
        or getattr(raw_pos, "risk_pct", None)
        or (raw_pos.get("risk_pct") if isinstance(raw_pos, dict) else None)
    )
    if p_rpct is not None:
        return max(0.05, p_rpct / base_risk_pct)
    p_rusd = finite_pos_float(
        getattr(raw_pos, "risk_amount_usd", None)
        or (raw_pos.get("risk_amount_usd") if isinstance(raw_pos, dict) else None)
    )
    if p_rusd is not None and eff_eq > 0:
        return max(0.05, (p_rusd / eff_eq * 100.0) / base_risk_pct)
    p_vol = extract_open_lot(raw_pos)
    if p_vol is None:
        return None
    return compute_risk_unit_for_position(
        sym_s,
        p_vol,
        base_risk_pct=base_risk_pct,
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
    """Compute Decimal-exact USD stop-loss heat for one open position (fail-closed on naked SL)."""
    pos_sym = getattr(pos, "symbol", None) or (pos.get("symbol") if isinstance(pos, dict) else None)
    if not pos_sym:
        return True, 0.0, ""
    pos_entry = getattr(pos, "entry_price", None) or (pos.get("entry_price") if isinstance(pos, dict) else None)
    pos_sl = (
        getattr(pos, "sl", None)
        or getattr(pos, "stop_loss", None)
        or (pos.get("sl") or pos.get("stop_loss") if isinstance(pos, dict) else None)
    )
    pos_vol: object = None
    for attr in ("volume", "lot_size", "requested_lot", "executed_lots"):
        cand = pos.get(attr) if isinstance(pos, dict) else getattr(pos, attr, None)
        if cand is not None and not isinstance(cand, bool):
            pos_vol = cand
            break
    pos_dir = getattr(pos, "direction", None) or (pos.get("direction") if isinstance(pos, dict) else "buy")
    pos_dir_norm = str(pos_dir).strip().lower()

    if pos_entry is None or pos_vol is None:
        return (
            False,
            0.0,
            f"Portfolio heat unverifiable: open position {pos_sym} missing entry_price or volume (fail-closed)",
        )
    try:
        pos_entry_f = float(pos_entry) if isinstance(pos_entry, (int, float, Decimal, str)) else 0.0
        pos_vol_f = float(pos_vol) if isinstance(pos_vol, (int, float, Decimal, str)) else 0.0
    except TypeError, ValueError:
        pos_entry_f, pos_vol_f = 0.0, 0.0
    if not math.isfinite(pos_entry_f) or pos_entry_f <= 0 or not math.isfinite(pos_vol_f) or pos_vol_f <= 0:
        return (
            False,
            0.0,
            (
                f"Portfolio heat unverifiable: open position {pos_sym} has non-finite/non-positive "
                f"entry_price={pos_entry!r} or volume={pos_vol!r} (fail-closed)"
            ),
        )

    pos_sym_str = str(pos_sym)
    if pos_sl and math.isfinite(float(pos_sl)) and float(pos_sl) > 0:
        d_entry = Decimal(str(pos_entry))
        d_sl = Decimal(str(pos_sl))
        d_sl_distance = abs(d_entry - d_sl)

        if pos_dir_norm == "buy" and float(pos_sl) >= pos_entry_f:
            return True, 0.0, f"{pos_sym_str}: $0 (breakeven)"
        if pos_dir_norm == "sell" and float(pos_sl) <= pos_entry_f:
            return True, 0.0, f"{pos_sym_str}: $0 (breakeven)"

        spec = await spec_resolver(pos_sym_str)
        if spec and spec.pip_size > 0 and spec.pip_value_per_lot > 0:
            d_pip_size = Decimal(str(spec.pip_size))
            d_pip_val = Decimal(str(spec.pip_value_per_lot))
            d_pos_vol = Decimal(str(pos_vol))
            d_sl_distance_pips = d_sl_distance / d_pip_size
            d_heat = d_sl_distance_pips * d_pip_val * d_pos_vol
            heat_usd = float(d_heat)
            return True, heat_usd, f"{pos_sym}: ~${heat_usd:.2f} (actual SL risk)"

        heat_usd = eff_equity * (default_risk_pct / 100.0)
        return True, heat_usd, f"{pos_sym}: ~${heat_usd:.2f} (estimated)"

    return (
        False,
        0.0,
        f"Portfolio heat rejected: open position {pos_sym_str} has no stop loss (unbounded ruin risk, fail-closed)",
    )


__all__ = [
    "compute_open_position_heat_usd",
    "compute_risk_unit_for_position",
    "compute_risk_unit_from_open_position",
    "evaluate_verified_paper_drawdown_pnls",
    "extract_open_lot",
    "finite_pos_float",
    "resolve_effective_equity",
]
