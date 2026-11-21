"""
Alpha validation metrics for post-backtest and walk-forward validation.
Tests if observed strategy returns are genuine market-neutral alpha or beta riding.

Implements:
1. Directional Imbalance check (<85% trades in single direction).
2. Half-Consistency test (Sortino > 0 in both first half and second half of sample).
3. Cost Stress Test (remains profitable under 2x execution/spread/commission costs).
"""

import math
from dataclasses import dataclass
from typing import Any, List, Optional, Sequence


@dataclass
class AlphaValidation:
    passed: bool
    directional_ok: bool
    half_consistent: bool
    cost_stress_ok: bool
    max_direction_pct: float
    h1_sortino: float
    h2_sortino: float
    stress_pnl: float
    details: str


def _calculate_sortino(returns: Sequence[float]) -> float:
    """Calculate Sortino ratio from return sequence."""
    if not returns or len(returns) < 2:
        return 0.0

    mean_ret = sum(returns) / len(returns)
    downside = [r for r in returns if r < 0.0]

    if not downside:
        # If zero negative returns, Sortino is positive and high
        return 10.0 if mean_ret > 0 else 0.0

    downside_var = sum(r * r for r in downside) / len(returns)
    downside_dev = math.sqrt(downside_var)

    if downside_dev < 1e-12:
        return 10.0 if mean_ret > 0 else 0.0

    return float(mean_ret / downside_dev)


def validate_alpha(
    trades: List[Any],
    equity_curve: Optional[List[float]] = None,
    cost_multiplier: float = 2.0,
    max_directional_threshold: float = 0.85,
    initial_equity: float = 10000.0,
    directional_bias_exempt: Optional[bool] = None,
) -> AlphaValidation:
    """
    Validate trade sequence against directional bias, split-sample consistency, and fee stress.

    Args:
        trades: List of trade objects (BacktestTrade) or dictionaries.
        equity_curve: Optional timeline of account equity values.
        cost_multiplier: Stress test multiplier for commission and slippage friction (default 2.0x).
        max_directional_threshold: Maximum allowed fraction of unidirectional trades (default 0.85).
        initial_equity: Initial account equity in dollars for converting percentage PnL (default 10000.0).
        directional_bias_exempt: Skip <85% single-direction check for regime-gated long-only equity strategies
            (e.g. Connors RSI2 US Equity mean-reversion inside US500 > SMA50).
    """
    if not trades:
        return AlphaValidation(
            passed=False,
            directional_ok=False,
            half_consistent=False,
            cost_stress_ok=False,
            max_direction_pct=0.0,
            h1_sortino=0.0,
            h2_sortino=0.0,
            stress_pnl=0.0,
            details="No trades to evaluate.",
        )

    from monika.domain.market.instrument_identity import is_equity_cfd_symbol

    if directional_bias_exempt is None:
        eq_mr_strategies = {"connors_rsi2_equity"}
        raw_sids = {
            str(
                getattr(t, "source_strategy_id", None)
                or getattr(t, "strategy_id", None)
                or ((t.get("strategy_id") or t.get("source_strategy_id")) if isinstance(t, dict) else "")
                or ""
            )
            .strip()
            .lower()
            for t in trades
        }
        non_empty_sids = {s for s in raw_sids if s}
        if non_empty_sids and non_empty_sids.issubset(eq_mr_strategies):
            directional_bias_exempt = True
        else:
            raw_syms = {
                str(getattr(t, "symbol", None) or (t.get("symbol") if isinstance(t, dict) else "") or "")
                .strip()
                .upper()
                for t in trades
            }
            non_empty_syms = {s for s in raw_syms if s}
            directional_bias_exempt = bool(non_empty_syms and all(is_equity_cfd_symbol(s) for s in non_empty_syms))

    # 1. Directional Imbalance Check
    directions = []
    for t in trades:
        d = getattr(t, "direction", None)
        if d is None and isinstance(t, dict):
            d = t.get("direction")
        if d:
            directions.append(str(d).upper())

    if directions:
        buy_count = sum(1 for d in directions if "BUY" in d or "LONG" in d)
        sell_count = sum(1 for d in directions if "SELL" in d or "SHORT" in d)
        max_dir_count = max(buy_count, sell_count)
        max_dir_pct = round(max_dir_count / len(directions), 3)
        directional_ok = True if directional_bias_exempt else (max_dir_pct <= max_directional_threshold)
    else:
        max_dir_pct = 0.5
        directional_ok = True

    # 2. Half-Consistency Test (Sortino H1 > 0 and Sortino H2 > 0)
    pnls = []
    for t in trades:
        pnl_pct = getattr(t, "pnl_pct", None) if not isinstance(t, dict) else t.get("pnl_pct")
        if pnl_pct is not None:
            pnls.append(float(pnl_pct))
        else:
            pnl_usd = (
                getattr(t, "pnl_usd", getattr(t, "pnl", 0.0))
                if not isinstance(t, dict)
                else t.get("pnl_usd", t.get("pnl", 0.0))
            )
            eq_base = initial_equity if initial_equity > 0 else 10000.0
            pnls.append((float(pnl_usd or 0.0) / eq_base) * 100.0)

    if equity_curve and len(equity_curve) >= 6:
        # Use equity curve return series (supports list of floats or list of dicts)
        eq_floats: List[float] = [
            float(p.get("equity", p.get("value", 0.0))) if isinstance(p, dict) else float(p) for p in equity_curve
        ]
        rets = [eq_floats[i] - eq_floats[i - 1] for i in range(1, len(eq_floats))]
    else:
        rets = pnls

    if len(rets) >= 4:
        mid = len(rets) // 2
        h1 = rets[:mid]
        h2 = rets[mid:]
        h1_sortino = round(_calculate_sortino(h1), 3)
        h2_sortino = round(_calculate_sortino(h2), 3)
        half_consistent = bool(h1_sortino > 0.0 and h2_sortino > 0.0)
    else:
        h1_sortino = round(_calculate_sortino(rets), 3)
        h2_sortino = h1_sortino
        half_consistent = bool(h1_sortino > 0.0)

    # 3. Cost Stress Test (Profitable under 2.0x friction)
    stress_pnls = []
    for t in trades:
        pnl_usd = getattr(t, "pnl_usd", None) if not isinstance(t, dict) else t.get("pnl_usd")
        if pnl_usd is None and hasattr(t, "realized_pnl"):
            pnl_usd = getattr(t, "realized_pnl", None)
        eq_pct = getattr(t, "pnl_equity_pct", None) if not isinstance(t, dict) else t.get("pnl_equity_pct")
        pnl_pct = getattr(t, "pnl_pct", None) if not isinstance(t, dict) else t.get("pnl_pct")

        if pnl_usd is not None:
            base_pnl_usd = float(pnl_usd)
        elif eq_pct is not None:
            base_pnl_usd = (float(eq_pct) / 100.0) * initial_equity
        elif pnl_pct is not None:
            base_pnl_usd = (float(pnl_pct) / 100.0) * initial_equity
        else:
            raw_pnl = getattr(t, "pnl", 0.0) if not isinstance(t, dict) else t.get("pnl", 0.0)
            base_pnl_usd = float(raw_pnl or 0.0)

        # Estimate cost or commission realistically based on asset profile
        comm = getattr(t, "commission", None)
        if comm is None and isinstance(t, dict):
            comm = t.get("commission")
        if comm is None:
            comm = getattr(t, "friction_usd", None)
            if comm is None and isinstance(t, dict):
                comm = t.get("friction_usd")
        if comm is None:
            sym = t.get("symbol") if isinstance(t, dict) else getattr(t, "symbol", None)
            raw_lots = (
                (t.get("executed_lots") if t.get("executed_lots") is not None else t.get("lots"))
                if isinstance(t, dict)
                else getattr(t, "executed_lots", getattr(t, "lots", None))
            )
            if raw_lots is not None and float(raw_lots) <= 0:
                raise ValueError(f"Invalid executed_lots={raw_lots!r} in cost stress test (must be > 0, fail-closed)")
            lots = float(raw_lots) if raw_lots is not None else 0.1
            if sym:
                from monika.domain.execution.market_friction import default_friction_for_symbol
                from monika.domain.risk.position_sizing import get_instrument_spec

                sym_u = str(sym).upper()
                profile = default_friction_for_symbol(sym_u)
                spec = get_instrument_spec(sym_u)
                pip_val = float(getattr(spec, "pip_value_per_lot", 10.0) or 10.0)
                total_pips = float(profile.get("spread_pips", 1.5)) + float(profile.get("slippage_pips", 0.5))
                comm = total_pips * pip_val * lots
            else:
                comm = 5.0 * lots
        comm = abs(float(comm or 0.0))

        # Extra cost penalty under multiplier
        extra_cost = comm * (cost_multiplier - 1.0)
        stress_pnls.append(base_pnl_usd - extra_cost)

    stress_total = round(sum(stress_pnls), 4)
    cost_stress_ok = bool(stress_total > 0.0)

    passed = bool(directional_ok and half_consistent and cost_stress_ok)

    details = (
        f"Directional={max_dir_pct:.1%} ({'PASS' if directional_ok else 'FAIL'}), "
        f"HalfConsistency=[H1={h1_sortino}, H2={h2_sortino}] ({'PASS' if half_consistent else 'FAIL'}), "
        f"CostStress2x=${stress_total:.2f} ({'PASS' if cost_stress_ok else 'FAIL'})"
    )

    return AlphaValidation(
        passed=passed,
        directional_ok=directional_ok,
        half_consistent=half_consistent,
        cost_stress_ok=cost_stress_ok,
        max_direction_pct=max_dir_pct,
        h1_sortino=h1_sortino,
        h2_sortino=h2_sortino,
        stress_pnl=stress_total,
        details=details,
    )
