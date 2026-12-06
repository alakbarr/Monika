"""Strategy-scoped EV-positive Risk-to-Reward (R:R) & spread/TP policy (pure Decimal, fail-closed).

Lives in ``core/risk/`` so ``core``, ``domain``, and ``application`` layers can all
import it as a single source of truth without violating ``.importlinter`` Contract 1.
Global default ``min_rr_ratio`` remains ``1.50`` for every strategy except explicitly
whitelisted EV-positive strategies whose server-derived calibrated win probability,
expected value, and spread-to-TP ratio satisfy strict mathematical bounds.
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
import math
from typing import Any

from monika.core.config.risk_defaults import DEFAULT_MIN_RR_RATIO

MACRO_COUNCIL_STRATEGY_ID = "macro_regime_council"
EV_RR_ALLOWED_STRATEGIES: frozenset[str] = frozenset({MACRO_COUNCIL_STRATEGY_ID})

MIN_SCOPED_RR_FLOOR = Decimal("0.20")
MAX_SCOPED_RR_CEILING = Decimal("10.0")
MIN_CALIBRATED_WIN_PROB = Decimal("0.80")
MIN_EV_SAFETY_MARGIN = Decimal("0.02")
FIXED_HORIZON_LOSS_SEVERITY = Decimal("0.65")
DEFAULT_MAX_SPREAD_TO_TP_RATIO = Decimal("0.06")
DEFAULT_BAYESIAN_PRIOR_N = Decimal("20")
MIN_LIVE_TRADES_FOR_DECAY = 5

# Server-derived calibrated win probabilities from 7-year zero-lookahead CAP8 parity
# (never trusted from LLM outputs or untrusted caller payloads).
SERVER_CALIBRATED_WIN_PROB: dict[tuple[str, str], Decimal] = {
    ("Indices", "A1_TREND_PB_BUY"): Decimal("0.817"),
    ("Indices", "A3_ASIA_SWEEP_BUY"): Decimal("0.817"),
    ("Indices", "A5_SESS_DRIFT_BUY"): Decimal("0.817"),
    ("Indices", "A6_MOM_CONT_BUY"): Decimal("0.817"),
    ("Metals", "A1_TREND_PB_BUY"): Decimal("0.826"),
    ("Metals", "A4_24H_SWEEP_BUY"): Decimal("0.826"),
    ("Metals", "A6_MOM_CONT_BUY"): Decimal("0.826"),
    ("Energy", "A1_TREND_PB_BUY"): Decimal("0.800"),
    ("Energy", "A4_24H_SWEEP_BUY"): Decimal("0.800"),
    ("Energy", "A5_SESS_DRIFT_BUY"): Decimal("0.800"),
    ("Crypto", "A2_RSI2_EXT_BUY"): Decimal("0.890"),
    ("Crypto", "A4_24H_SWEEP_BUY"): Decimal("0.890"),
    ("Crypto", "A6_MOM_CONT_BUY"): Decimal("0.890"),
    ("FX_Crosses", "A4_24H_SWEEP_BUY"): Decimal("0.825"),
    ("FX_Crosses", "A4_24H_SWEEP_SELL"): Decimal("0.825"),
}


def to_positive_decimal(value: Any) -> Decimal | None:
    """Parse a finite strictly positive Decimal from scalar input; fail closed on bool/NaN/<=0."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, float) and not math.isfinite(value):
        return None
    try:
        dec = value if isinstance(value, Decimal) else Decimal(str(value).strip())
    except InvalidOperation, ValueError, TypeError:
        return None
    if not dec.is_finite() or dec <= Decimal("0"):
        return None
    return dec


def to_non_negative_decimal(value: Any) -> Decimal | None:
    """Parse a finite non-negative Decimal; fail closed on bool/NaN/<0."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, float) and not math.isfinite(value):
        return None
    try:
        dec = value if isinstance(value, Decimal) else Decimal(str(value).strip())
    except InvalidOperation, ValueError, TypeError:
        return None
    if not dec.is_finite() or dec < Decimal("0"):
        return None
    return dec


def compute_bayesian_live_win_prob(
    prior_prob: Any,
    *,
    live_wins: int = 0,
    live_losses: int = 0,
    prior_effective_n: Decimal = DEFAULT_BAYESIAN_PRIOR_N,
) -> Decimal:
    """Compute Beta-Binomial posterior win probability using pure Decimal arithmetic; fail closed on invalid args."""
    p0 = to_positive_decimal(prior_prob)
    n0 = to_positive_decimal(prior_effective_n)
    if p0 is None or p0 > Decimal("1") or n0 is None:
        return Decimal("0")
    if (
        isinstance(live_wins, bool)
        or not isinstance(live_wins, int)
        or isinstance(live_losses, bool)
        or not isinstance(live_losses, int)
        or live_wins < 0
        or live_losses < 0
    ):
        return Decimal("0")
    if live_wins == 0 and live_losses == 0:
        return p0
    alpha0 = p0 * n0
    total = n0 + Decimal(live_wins + live_losses)
    return (alpha0 + Decimal(live_wins)) / total


def lookup_server_win_prob(asset_class: str | None, archetype_id: str | None) -> Decimal | None:
    """Return server-derived calibrated win probability for ``(asset_class, archetype_id)``."""
    ac = str(asset_class or "").strip()
    arch = str(archetype_id or "").strip().upper()
    if not ac or not arch:
        return None
    return SERVER_CALIBRATED_WIN_PROB.get((ac, arch))


def resolve_effective_min_rr(
    settings: dict[str, Any] | None,
    *,
    source_strategy_id: str | None = None,
    live_wins: int = 0,
    live_losses: int = 0,
    prior_prob: Decimal | None = None,
) -> Decimal:
    """Resolve effective minimum R:R ratio as Decimal (reverts to global 1.50 on Bayesian live EV decay)."""
    risk_cfg = (settings or {}).get("trading", {}).get("risk", {}) if isinstance(settings, dict) else {}
    if not isinstance(risk_cfg, dict):
        risk_cfg = {}

    base_raw = risk_cfg.get("min_rr_ratio", DEFAULT_MIN_RR_RATIO)
    base_min = to_positive_decimal(base_raw)
    if base_min is None:
        base_min = Decimal(str(DEFAULT_MIN_RR_RATIO))

    strat = str(source_strategy_id or "").strip().lower()
    if strat not in EV_RR_ALLOWED_STRATEGIES:
        return base_min

    overrides = risk_cfg.get("strategy_min_rr_overrides")
    if not isinstance(overrides, dict) or strat not in overrides:
        return base_min

    scoped = to_positive_decimal(overrides.get(strat))
    if scoped is None or scoped < MIN_SCOPED_RR_FLOOR or scoped > MAX_SCOPED_RR_CEILING:
        return base_min

    if (
        isinstance(live_wins, bool)
        or isinstance(live_losses, bool)
        or not isinstance(live_wins, int)
        or not isinstance(live_losses, int)
        or live_wins < 0
        or live_losses < 0
    ):
        return base_min
    if (live_wins + live_losses) >= MIN_LIVE_TRADES_FOR_DECAY:
        eff_prior = prior_prob if prior_prob is not None else Decimal("0.50")
        posterior = compute_bayesian_live_win_prob(
            eff_prior,
            live_wins=live_wins,
            live_losses=live_losses,
        )
        if posterior < MIN_CALIBRATED_WIN_PROB:
            return base_min

    return scoped


def resolve_effective_min_rr_float(
    settings: dict[str, Any] | None,
    *,
    source_strategy_id: str | None = None,
    live_wins: int = 0,
    live_losses: int = 0,
    prior_prob: Decimal | None = None,
) -> float:
    """Float convenience wrapper around :func:`resolve_effective_min_rr`."""
    return float(
        resolve_effective_min_rr(
            settings,
            source_strategy_id=source_strategy_id,
            live_wins=live_wins,
            live_losses=live_losses,
            prior_prob=prior_prob,
        )
    )


def validate_spread_to_tp_ratio(
    *,
    spread_cost: Any,
    tp_distance: Any,
    max_ratio: Any = DEFAULT_MAX_SPREAD_TO_TP_RATIO,
) -> tuple[bool, str]:
    """Fail-closed check enforcing ``spread_cost / tp_distance <= max_ratio``."""
    sp = to_non_negative_decimal(spread_cost)
    tp = to_positive_decimal(tp_distance)
    cap = to_positive_decimal(max_ratio)
    if sp is None or tp is None or cap is None:
        return False, "spread_to_tp_invalid_inputs_fail_closed"
    ratio = sp / tp
    if ratio > cap:
        return False, f"spread_to_tp_ratio {ratio:.4f} exceeds cap {cap:.4f}"
    return True, f"spread_to_tp_ratio={ratio:.4f} <= {cap:.4f}"


def validate_ev_positive_rr(
    *,
    entry_price: Any,
    stop_loss: Any,
    take_profit: Any,
    direction: str | None,
    spread_cost: Any,
    asset_class: str | None,
    archetype_id: str | None,
    settings: dict[str, Any] | None,
    source_strategy_id: str | None,
    live_wins: int = 0,
    live_losses: int = 0,
) -> tuple[bool, str]:
    """Fail-closed validation of strategy-scoped EV-positive R:R contract with Bayesian live decay."""
    strat = str(source_strategy_id or "").strip().lower()
    if strat not in EV_RR_ALLOWED_STRATEGIES:
        return False, f"strategy '{strat or 'unknown'}' is not eligible for EV-positive R:R override"

    entry = to_positive_decimal(entry_price)
    sl = to_positive_decimal(stop_loss)
    tp = to_positive_decimal(take_profit)
    if entry is None or sl is None or tp is None:
        return False, "EV-positive R:R rejected: missing, non-finite, or non-positive coordinates"

    dir_low = str(direction or "").strip().lower()
    if dir_low == "buy":
        if not (sl < entry < tp):
            return False, "EV-positive R:R rejected: invalid BUY bracket geometry"
        sl_dist = entry - sl
        tp_dist = tp - entry
    elif dir_low == "sell":
        if not (tp < entry < sl):
            return False, "EV-positive R:R rejected: invalid SELL bracket geometry"
        sl_dist = sl - entry
        tp_dist = entry - tp
    else:
        return False, f"EV-positive R:R rejected: invalid direction '{direction}'"

    p_cal = lookup_server_win_prob(asset_class, archetype_id)
    if p_cal is None:
        return False, f"EV-positive R:R rejected: unknown server calibration for ({asset_class}, {archetype_id})"

    total_live = (
        live_wins + live_losses
        if isinstance(live_wins, int)
        and not isinstance(live_wins, bool)
        and isinstance(live_losses, int)
        and not isinstance(live_losses, bool)
        and live_wins >= 0
        and live_losses >= 0
        else -1
    )
    p_effective = (
        compute_bayesian_live_win_prob(p_cal, live_wins=live_wins, live_losses=live_losses)
        if total_live >= MIN_LIVE_TRADES_FOR_DECAY
        else (Decimal("0") if total_live < 0 else p_cal)
    )
    rr = tp_dist / sl_dist
    min_rr = resolve_effective_min_rr(
        settings,
        source_strategy_id=strat,
        live_wins=live_wins,
        live_losses=live_losses,
        prior_prob=p_cal,
    )
    if rr < min_rr:
        return False, f"EV-positive R:R rejected: rr={rr:.4f} < min_rr={min_rr:.4f}"

    effective_sl = sl_dist * FIXED_HORIZON_LOSS_SEVERITY
    breakeven_wr = effective_sl / (effective_sl + tp_dist)
    required_wr = max(MIN_CALIBRATED_WIN_PROB, breakeven_wr + MIN_EV_SAFETY_MARGIN)
    if p_effective < required_wr:
        return False, (
            f"EV-positive R:R rejected: p_cal={p_effective:.4f} (prior={p_cal:.4f}, w={live_wins}, l={live_losses}) "
            f"< required={required_wr:.4f}"
        )

    ev_r = p_effective * rr - (Decimal("1") - p_effective) * FIXED_HORIZON_LOSS_SEVERITY
    if ev_r <= Decimal("0"):
        return False, f"EV-positive R:R rejected: non-positive expectancy ev_r={ev_r:.4f}"

    risk_cfg = (settings or {}).get("trading", {}).get("risk", {}) if isinstance(settings, dict) else {}
    max_sp_ratio = (
        risk_cfg.get("max_spread_to_tp_ratio", DEFAULT_MAX_SPREAD_TO_TP_RATIO)
        if isinstance(risk_cfg, dict)
        else DEFAULT_MAX_SPREAD_TO_TP_RATIO
    )
    sp_ok, sp_reason = validate_spread_to_tp_ratio(
        spread_cost=spread_cost,
        tp_distance=tp_dist,
        max_ratio=max_sp_ratio if max_sp_ratio is not None else DEFAULT_MAX_SPREAD_TO_TP_RATIO,
    )
    if not sp_ok:
        return False, f"EV-positive R:R rejected: {sp_reason}"

    return True, f"ev_positive_rr_ok(rr={rr:.4f}, p_cal={p_effective:.3f}, ev_r={ev_r:+.4f}, {sp_reason})"


__all__ = [
    "DEFAULT_BAYESIAN_PRIOR_N",
    "DEFAULT_MAX_SPREAD_TO_TP_RATIO",
    "EV_RR_ALLOWED_STRATEGIES",
    "FIXED_HORIZON_LOSS_SEVERITY",
    "MACRO_COUNCIL_STRATEGY_ID",
    "MAX_SCOPED_RR_CEILING",
    "MIN_CALIBRATED_WIN_PROB",
    "MIN_EV_SAFETY_MARGIN",
    "MIN_LIVE_TRADES_FOR_DECAY",
    "MIN_SCOPED_RR_FLOOR",
    "SERVER_CALIBRATED_WIN_PROB",
    "compute_bayesian_live_win_prob",
    "lookup_server_win_prob",
    "resolve_effective_min_rr",
    "resolve_effective_min_rr_float",
    "to_non_negative_decimal",
    "to_positive_decimal",
    "validate_ev_positive_rr",
    "validate_spread_to_tp_ratio",
]
