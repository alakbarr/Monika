"""
Deterministic (non-LLM) risk personas.

Persona conservative/aggressive/neutral sebelumnya dihasilkan lewat LLM call terpisah,
padahal system prompt-nya SUDAH mendiktekan rumus persis (mis. "veto_trade=true ONLY if
R:R < 1.5"). `debate_node._apply_deterministic_risk_clamp` sudah menimpa ulang hasil akhir
secara deterministik apapun output LLM-nya — membuktikan lapisan LLM di sini dekoratif.
Fungsi-fungsi berikut mereplikasi rumus PERSIS yang sebelumnya ada di prompt masing-masing
persona, menghasilkan schema output yang sama (drop-in replacement).
"""

import math
from typing import Any


def _resolve_conservative_position_cap(state: dict[str, Any], ctx: dict[str, Any]) -> int | None:
    """Resolve conservative concentration veto threshold; returns None on invalid/non-positive capacity (fail closed)."""
    if "max_concurrent_positions" in state:
        raw_max = state.get("max_concurrent_positions")
    elif "max_concurrent_positions" in ctx:
        raw_max = ctx.get("max_concurrent_positions")
    else:
        return 3
    if raw_max is None or isinstance(raw_max, bool):
        return None
    try:
        max_f = float(raw_max)
    except TypeError, ValueError:
        return None
    if not math.isfinite(max_f) or max_f <= 0:
        return None
    max_pos = int(max_f)
    if max_pos <= 0:
        return None
    return max(1, min(max_pos, math.ceil(max_pos * 0.8)))


def analyze_risk_conservative(ctx: dict) -> dict:
    state = ctx.get("actual_risk_state") or {}
    daily_pnl_pct = state.get("daily_pnl_pct", 0.0)
    open_positions = state.get("open_positions", 0)
    heat_pct = state.get("portfolio_heat_pct", 0.0)
    confluence = ctx.get("confluence_score") or 0

    veto = False
    reasons = []
    if daily_pnl_pct <= -1.5:
        veto = True
        reasons.append(f"Rule1: daily_pnl_pct={daily_pnl_pct:.2f}% <= -1.5%")
    pos_cap = _resolve_conservative_position_cap(state, ctx)
    if pos_cap is None:
        veto = True
        reasons.append("Rule2: invalid or halted max_concurrent_positions (Fail-Closed)")
    elif open_positions >= pos_cap:
        veto = True
        reasons.append(f"Rule2: open_positions={open_positions} >= {pos_cap}")
    if heat_pct > 3.0:
        multiplier = 0.5
        reasons.append(f"Rule3: portfolio_heat_pct={heat_pct:.2f}% > 3.0% -> cap 0.5")
    else:
        multiplier = 0.90 if confluence >= 10 else 0.70
        reasons.append(f"Rule4: confluence={confluence} -> base_multiplier={multiplier}")
    if veto:
        multiplier = 0.0
    return {
        "risk_profile_assessment": "CONSERVATIVE (deterministic): " + "; ".join(reasons),
        "recommended_multiplier": round(multiplier, 3),
        "veto_trade": veto,
    }


def analyze_risk_aggressive(ctx: dict, min_rr_ratio: float = 1.5) -> dict:
    rr_ratio = ctx.get("rr_ratio")
    sl_beyond_structure = ctx.get("sl_beyond_structure", False)
    confluence = ctx.get("confluence_score") or 0
    state = ctx.get("actual_risk_state") or {}
    daily_pnl_pct = state.get("daily_pnl_pct", 0.0)
    open_positions = state.get("open_positions", 0)

    veto = False
    reasons = []
    if daily_pnl_pct <= -3.5:
        veto = True
        reasons.append(f"Rule0: daily_pnl_pct={daily_pnl_pct:.2f}% <= -3.5% aggressive hard ceiling")
    if open_positions >= 5:
        veto = True
        reasons.append(f"Rule0: open_positions={open_positions} >= 5 maximum aggressive capacity")
    if rr_ratio is None or rr_ratio < min_rr_ratio:
        veto = True
        reasons.append(f"Rule1: R:R={'None' if rr_ratio is None else f'{rr_ratio:.2f}'} < {min_rr_ratio} (Fail-Closed)")
    if not sl_beyond_structure:
        veto = True
        reasons.append("Rule1: SL not beyond structural level")
    if confluence < 5:
        veto = True
        reasons.append(f"Rule1: confluence_score={confluence} < 5")
    if veto:
        multiplier = 0.0
    else:
        multiplier = 1.6 if confluence >= 9 else 1.0
        reasons.append(f"Rule2: confluence={confluence} -> multiplier={multiplier}")
    return {
        "risk_profile_assessment": "AGGRESSIVE (deterministic): " + "; ".join(reasons),
        "recommended_multiplier": round(multiplier, 3),
        "veto_trade": veto,
    }


def analyze_risk_neutral(ctx: dict, min_rr_ratio: float = 1.5) -> dict:
    state = ctx.get("actual_risk_state") or {}
    daily_pnl_pct = state.get("daily_pnl_pct", 0.0)
    heat_pct = state.get("portfolio_heat_pct", 0.0)
    open_positions = state.get("open_positions", 0)
    confluence = ctx.get("confluence_score") or 0
    rr_ratio = ctx.get("rr_ratio")

    veto = False
    reasons = []
    if heat_pct > 4.0 and confluence < 9:
        veto = True
        reasons.append(f"Rule1a: heat_pct={heat_pct:.2f}% > 4.0% AND confluence={confluence} < 9")
    if daily_pnl_pct <= -2.0:
        veto = True
        reasons.append(f"Rule1b: daily_pnl_pct={daily_pnl_pct:.2f}% <= -2.0%")
    if rr_ratio is None or rr_ratio < min_rr_ratio:
        veto = True
        reasons.append(
            f"Rule1c: R:R={'None' if rr_ratio is None else f'{rr_ratio:.2f}'} < min_rr_ratio={min_rr_ratio} (Fail-Closed)"
        )

    penalty_pos = 0.15 * max(0, open_positions - 1)
    penalty_pnl = 0.2 if daily_pnl_pct < -1.0 else 0.0
    multiplier = max(0.4, min(1.5, 1.0 - penalty_pos - penalty_pnl))
    reasons.append(f"Rule2: 1.0 - {penalty_pos:.2f} - {penalty_pnl:.2f} = {multiplier:.3f}")
    if veto:
        multiplier = 0.0
    return {
        "risk_profile_assessment": "NEUTRAL (deterministic): " + "; ".join(reasons),
        "recommended_multiplier": round(multiplier, 3),
        "veto_trade": veto,
    }


def make_portfolio_decision_deterministic(risk_debate_states: dict) -> dict:
    cons = risk_debate_states.get("conservative", {})
    agg = risk_debate_states.get("aggressive", {})
    neu = risk_debate_states.get("neutral", {})
    multipliers = [
        cons.get("recommended_multiplier", 1.0),
        agg.get("recommended_multiplier", 1.0),
        neu.get("recommended_multiplier", 1.0),
    ]
    veto_count = sum(1 for d in (cons, agg, neu) if d.get("veto_trade"))

    # Unilateral Veto: Conservative persona represents mechanical hard risk limits.
    # If Conservative persona vetoes, it cannot be overridden by aggressive/neutral personas.
    if cons.get("veto_trade"):
        assessment = cons.get("risk_profile_assessment", "Conservative hard limit breach")
        return {
            "approval": False,
            "recommended_risk_multiplier": 0.0,
            "reason": f"Deterministic PM: Conservative persona enforced unilateral veto ({assessment}).",
        }

    approval = veto_count < 2
    avg_multiplier = sum(multipliers) / len(multipliers) if approval else 0.0
    reason = (
        f"Deterministic PM: avg_multiplier={avg_multiplier:.3f} "
        f"(C={multipliers[0]:.2f}, A={multipliers[1]:.2f}, N={multipliers[2]:.2f}), "
        f"veto_count={veto_count}/3"
    )
    return {"approval": approval, "recommended_risk_multiplier": round(avg_multiplier, 3), "reason": reason}
