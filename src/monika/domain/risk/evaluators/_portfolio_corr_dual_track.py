"""Dual-track-aware correlation, copula tail-risk, and strict Decimal helpers."""

from __future__ import annotations

import logging
import math
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

import monika.core.primitives.clock as clock
from monika.core.risk.quant_scorecard import resolve_effective_strategy_slot
from monika.core.risk.sleeve_policy import CORE_QUANT_ISOLATED_STRATEGIES
from monika.domain.market.instrument_identity import canonical_symbol, is_equity_cfd_symbol
from monika.domain.risk.evaluators._council_risk_helpers import _extract_entry_fields, classify_engine_leg

logger = logging.getLogger(__name__)
DEFAULT_COPULA_TAIL_THRESHOLD: Decimal = Decimal("0.40")
MIN_COPULA_SAMPLES: int = 30


def to_decimal_strict(value: object) -> Decimal | None:
    """Convert numeric input to finite Decimal via str(), rejecting bool/None/NaN/Inf."""
    if value is None or isinstance(value, bool):
        return None
    try:
        dec = value if isinstance(value, Decimal) else Decimal(str(value))
    except InvalidOperation, ValueError, TypeError:
        return None
    return dec if dec.is_finite() else None


def is_slot_decay_eligible(
    symbol: str, source_strategy_id: str | None, decision_source: str | None, risk_cfg: dict[str, Any]
) -> bool:
    """Return True when candidate qualifies for slot-decay portfolio heat ceiling expansion."""
    if is_equity_cfd_symbol(symbol) and bool(risk_cfg.get("slot_decay_weights")):
        return True
    slot = resolve_effective_strategy_slot(source_strategy_id, decision_source)
    return bool(slot and slot in CORE_QUANT_ISOLATED_STRATEGIES and bool(risk_cfg.get("group_slot_decay_weights")))


def scope_copula_symbols(
    entries: list[Any],
    *,
    exclude_symbol: str,
    source_strategy_id: str | None = None,
    decision_source: str | None = None,
) -> list[str]:
    """Return unique peer symbols scoped to candidate engine leg (+ untagged defaults)."""
    excl_canon = canonical_symbol(exclude_symbol)
    req_leg = classify_engine_leg(source_strategy_id, decision_source, symbol=exclude_symbol)
    seen: set[str] = set()
    scoped: list[str] = []
    for entry in entries:
        e_sym, e_strat, e_dec = _extract_entry_fields(entry)
        if not e_sym or canonical_symbol(e_sym) == excl_canon:
            continue
        if req_leg != "default" and classify_engine_leg(e_strat, e_dec, symbol=e_sym) not in (req_leg, "default"):
            continue
        if e_sym not in seen:
            seen.add(e_sym)
            scoped.append(e_sym)
    return scoped


async def evaluate_dynamic_correlation_matrix(
    dyn_matrix: Any,
    session: Any,
    candidate_pos: dict[str, Any],
    pos_list: list[dict[str, Any]],
    *,
    eff_corr_limit: float,
    has_slot_decay_eq: bool,
    as_of: datetime | None = None,
) -> tuple[bool, str] | None:
    """Evaluate DynamicCorrelationMatrix heat & contagion; return rejection or None."""
    try:
        all_positions = pos_list + [candidate_pos]
        syms = list({p["symbol"] for p in all_positions})
        corr_matrix = await dyn_matrix.get_matrix(session, syms, as_of=as_of)
        if not corr_matrix:
            return None
        heat = dyn_matrix.calculate_portfolio_heat(all_positions, corr_matrix)
        port_heat = to_decimal_strict(heat.get("portfolio_heat", 0.0))
        limit_dec = to_decimal_strict(eff_corr_limit)
        if port_heat is not None and limit_dec is not None and port_heat > limit_dec:
            return False, (
                f"Correlated exposure limit exceeded: calculated portfolio heat {float(port_heat):.2f} > limit {eff_corr_limit}"
            )
        if heat.get("is_fused") and not has_slot_decay_eq:
            return False, (
                f"Correlation contagion fused: portfolio graph edge density {heat.get('edge_density', 0.0):.2f} >= 0.32 critical contagion threshold"
            )
    except Exception as exc:
        logger.debug("DynamicCorrelationMatrix evaluation fallback: %s", exc)
    return None


async def evaluate_copula_tail_risk_pairs(
    repo: Any,
    session: Any,
    symbol: str,
    active_symbols: list[str],
    *,
    as_of: datetime | None = None,
    tail_threshold: Decimal = DEFAULT_COPULA_TAIL_THRESHOLD,
) -> tuple[bool, str]:
    """Run Clayton copula lower-tail dependence check against scoped peer symbols."""
    import numpy as np

    from monika.domain.ports import get_default_copula_tail_risk_fitter

    fitter = get_default_copula_tail_risk_fitter()
    if not callable(fitter):
        return True, "Copula fitter unavailable"
    now = as_of or clock.now()
    kw: dict[str, Any] = {
        "timeframe": "H1",
        "start_time": now - timedelta(days=60),
        "end_time": now,
        "descending": False,
        "series_kind": "ohlcv",
        "session": session,
    }
    c_rows = await repo.get_series_points(symbol=symbol, **kw)
    if len(c_rows) < MIN_COPULA_SAMPLES:
        return True, "Insufficient candle history for copula tail risk"
    c_dict = {row[0]: float(row[1]) for row in c_rows}
    for other_sym in active_symbols:
        o_rows = await repo.get_series_points(symbol=other_sym, **kw)
        if len(o_rows) < MIN_COPULA_SAMPLES:
            continue
        o_dict = {row[0]: float(row[1]) for row in o_rows}
        ts = sorted(set(c_dict).intersection(o_dict))
        if len(ts) < MIN_COPULA_SAMPLES:
            continue
        c_arr = np.array([c_dict[t] for t in ts], dtype=float)
        o_arr = np.array([o_dict[t] for t in ts], dtype=float)
        fit_res = fitter(np.diff(c_arr) / c_arr[:-1], np.diff(o_arr) / o_arr[:-1])
        lam = to_decimal_strict(fit_res.get("lower_tail_dependence", 0.0) if isinstance(fit_res, dict) else 0.0)
        if lam is None or not math.isfinite(float(lam)):
            return False, f"Copula tail risk unverifiable: non-finite lambda with {other_sym} (fail-closed)"
        if lam > tail_threshold:
            return (
                False,
                f"Extreme crash contagion tail risk: Clayton lambda={float(lam):.2f} > {float(tail_threshold):.2f} with active position in {other_sym}",
            )
    return True, "Copula tail risk within institutional limits"
