"""Isolated risk helper functions for Macro-Regime Archetype Council and Hybrid leg scoping.

Keeps ``execution_checks.py``, ``market_checks.py``, ``portfolio_checks.py``,
and ``portfolio_correlation_gate.py`` well under the 800 LOC ceiling while
enforcing per-leg capacity, ``quant_priority_exclusive`` index overlap,
leg-scoped contagion isolation, and fail-closed spread-to-TP budgets.
"""

from __future__ import annotations

import math
from typing import Any

from monika.core.risk.ev_rr_policy import (
    lookup_server_win_prob,
    resolve_effective_min_rr,
    validate_ev_positive_rr,
    validate_spread_to_tp_ratio,
)
from monika.core.risk.quant_scorecard import (
    extract_macro_council_scorecard,
    is_macro_council_source,
    resolve_effective_strategy_slot,
)
from monika.core.risk.sleeve_policy import get_sleeve_policy
from monika.domain.market.instrument_identity import canonical_symbol, is_equity_cfd_symbol

US_INDEX_OVERLAP_SYMBOLS: frozenset[str] = frozenset({"US100", "USTEC", "US500", "US30"})
INDEX_IBS_STRATEGY_ID: str = "index_ibs_pullback"
_ISOLATED_LEGS: frozenset[str] = frozenset(
    {"ai_council", "index_ibs", "us_equity", "quant_metals", "trend_crypto", "fx_carry"}
)


def _extract_entry_fields(entry: Any, *, default_symbol: str = "") -> tuple[str, str | None, str | None]:
    """Extract (symbol, source_strategy_id, decision_source) from dict, 4-tuple snapshot row, or ORM/dataclass."""
    if isinstance(entry, (tuple, list)):
        strat = entry[1] if len(entry) >= 2 else None
        dec = entry[3] if len(entry) >= 4 else None
        return default_symbol, (str(strat) if strat else None), (str(dec) if dec else None)
    if isinstance(entry, dict):
        sym = str(entry.get("symbol") or default_symbol).strip()
        strat = entry.get("source_strategy_id") or entry.get("strategy_id")
        dec = entry.get("decision_source")
        return sym, (str(strat) if strat else None), (str(dec) if dec else None)
    sym = str(getattr(entry, "symbol", None) or default_symbol).strip()
    strat = getattr(entry, "source_strategy_id", None) or getattr(entry, "strategy_id", None)
    dec = getattr(entry, "decision_source", None)
    return sym, (str(strat) if strat else None), (str(dec) if dec else None)


def classify_engine_leg(
    source_strategy_id: str | None = None,
    decision_source: str | None = None,
    symbol: str | None = None,
) -> str:
    """Classify a candidate or open position into its isolated hybrid engine leg via SleevePolicy SSOT."""
    if is_macro_council_source(source_strategy_id, decision_source):
        return "ai_council"
    slot = resolve_effective_strategy_slot(source_strategy_id, decision_source)
    pol = get_sleeve_policy(slot)
    if pol is not None:
        return pol.engine_leg
    if slot is None and symbol and is_equity_cfd_symbol(symbol):
        return "us_equity"
    return "default"


def scope_entries_to_engine_leg(
    entries: list[Any],
    *,
    source_strategy_id: str | None = None,
    decision_source: str | None = None,
    symbol: str | None = None,
) -> list[Any]:
    """Filter exposure entries to the candidate's engine leg while keeping untagged manual positions fail-closed.

    For legacy/non-hybrid callers (leg == ``default``), returns ``entries`` unchanged.
    """
    req_leg = classify_engine_leg(source_strategy_id, decision_source, symbol=symbol)
    if req_leg not in _ISOLATED_LEGS:
        return list(entries)

    scoped: list[Any] = []
    for entry in entries:
        e_sym, e_strat, e_dec = _extract_entry_fields(entry)
        e_leg = classify_engine_leg(e_strat, e_dec, symbol=e_sym)
        if e_leg == req_leg or e_leg == "default":
            scoped.append(entry)
    return scoped


def check_per_leg_position_cap(
    entries: list[Any],
    *,
    source_strategy_id: str | None = None,
    decision_source: str | None = None,
    symbol: str | None = None,
    risk_cfg: dict[str, Any] | None = None,
) -> tuple[bool, str]:
    """Enforce per-leg concurrency ceilings (6 US Eq / 3 Index IBS / 8 AI Council) inside global cap."""
    cfg = risk_cfg if isinstance(risk_cfg, dict) else {}
    req_leg = classify_engine_leg(source_strategy_id, decision_source, symbol=symbol)
    if req_leg == "ai_council":
        raw_cap = cfg.get("ai_council_max_concurrent")
        cap = int(raw_cap) if raw_cap is not None else 8
        leg_label = "ai_council"
    elif req_leg == "index_ibs":
        raw_cap = cfg.get("index_ibs_max_concurrent")
        if raw_cap is None:
            return True, "per_leg_cap_not_configured"
        cap = int(raw_cap)
        leg_label = "index_ibs"
    elif req_leg == "us_equity":
        raw_cap = cfg.get("us_equity_max_concurrent")
        if raw_cap is None:
            return True, "per_leg_cap_not_configured"
        cap = int(raw_cap)
        leg_label = "us_equity"
    elif req_leg == "quant_metals":
        raw_cap = cfg.get("metals_max_concurrent")
        if raw_cap is None:
            return True, "per_leg_cap_not_configured"
        cap = int(raw_cap)
        leg_label = "quant_metals"
    elif req_leg == "trend_crypto":
        raw_cap = cfg.get("crypto_max_concurrent")
        if raw_cap is None:
            return True, "per_leg_cap_not_configured"
        cap = int(raw_cap)
        leg_label = "trend_crypto"
    elif req_leg == "fx_carry":
        raw_grp = cfg.get("group_position_limits")
        raw_cap = raw_grp.get("FX_CROSSES") if isinstance(raw_grp, dict) else None
        if raw_cap is None:
            return True, "per_leg_cap_not_configured"
        cap = int(raw_cap)
        leg_label = "fx_carry"
    else:
        return True, "per_leg_cap_na"

    leg_count = 0
    for entry in entries:
        e_sym, e_strat, e_dec = _extract_entry_fields(entry)
        if classify_engine_leg(e_strat, e_dec, symbol=e_sym) == req_leg:
            leg_count += 1

    if leg_count >= cap:
        return False, f"Per-leg max concurrent reached for {leg_label}: {leg_count}/{cap}"
    if bool(cfg.get("three_track_isolation_enabled", False)):
        from decimal import Decimal
        from monika.domain.risk.three_track_isolation import check_three_track_admission, classify_three_track

        req_track = classify_three_track(source_strategy_id, decision_source)
        open_heat = Decimal("0")
        for entry in entries:
            e_sym, e_strat, e_dec = _extract_entry_fields(entry)
            if classify_three_track(e_strat, e_dec) == req_track:
                raw_rp = (
                    entry.get("risk_percent", entry.get("risk_pct", 0))
                    if isinstance(entry, dict)
                    else getattr(entry, "risk_percent", 0)
                )
                if raw_rp is not None and not isinstance(raw_rp, bool):
                    open_heat += Decimal(str(raw_rp))
        ok_3t, reason_3t = check_three_track_admission(
            entries,
            symbol=symbol or "",
            source_strategy_id=source_strategy_id,
            decision_source=decision_source,
            track_open_heat_pct=open_heat,
        )
        if not ok_3t:
            return False, reason_3t
    return True, f"per_leg_ok({leg_label}={leg_count}/{cap})"


def resolve_currency_concentration_limits(
    risk_cfg: dict[str, Any] | None, corr_limit_val: float
) -> tuple[int, int | None]:
    """Resolve systemic net-USD and optional net-JPY directional concentration limits from risk config."""
    cfg = risk_cfg if isinstance(risk_cfg, dict) else {}
    raw_usd = cfg.get("max_usd_exposure")
    eff_max_usd = int(raw_usd) if raw_usd is not None else int(corr_limit_val)
    raw_jpy = cfg.get("max_jpy_exposure")
    eff_max_jpy = int(raw_jpy) if raw_jpy is not None else None
    return eff_max_usd, eff_max_jpy


def check_index_overlap_policy(
    entries: list[Any],
    *,
    symbol: str,
    source_strategy_id: str | None = None,
    decision_source: str | None = None,
    risk_cfg: dict[str, Any] | None = None,
    entries_already_symbol_filtered: bool = False,
) -> tuple[bool, str]:
    """Enforce bidirectional exclusive index overlap between ``index_ibs`` and ``ai_council`` legs."""
    cfg = risk_cfg if isinstance(risk_cfg, dict) else {}
    policy = str(cfg.get("index_overlap_policy") or "allow_both").strip().lower()
    if policy not in ("quant_priority_exclusive", "bidirectional_exclusive", "mutual_exclusive"):
        return True, "index_overlap_policy_allow_both"

    canon_target = canonical_symbol(symbol)
    if canon_target not in US_INDEX_OVERLAP_SYMBOLS:
        return True, "index_overlap_non_us_index"

    req_leg = classify_engine_leg(source_strategy_id, decision_source, symbol=symbol)
    if req_leg not in ("ai_council", "index_ibs"):
        return True, "index_overlap_quant_priority_granted"
    blocking_leg = "index_ibs" if req_leg == "ai_council" else "ai_council"

    fallback_sym = symbol if entries_already_symbol_filtered else ""
    for entry in entries:
        e_sym, e_strat, e_dec = _extract_entry_fields(entry, default_symbol=fallback_sym)
        if not e_sym or canonical_symbol(e_sym) != canon_target:
            continue
        if classify_engine_leg(e_strat, e_dec, symbol=e_sym) == blocking_leg:
            return (
                False,
                f"{policy}: active {blocking_leg} exposure on {symbol} blocks {req_leg}",
            )
    return True, "index_overlap_clear"


def validate_council_spread_to_tp(
    *,
    spread_cost: float | None,
    sizing: Any | None,
    settings: dict[str, Any] | None,
    source_strategy_id: str | None = None,
    decision_source: str | None = None,
) -> tuple[bool, str]:
    """Enforce ``spread_cost / tp_dist <= max_spread_to_tp_ratio`` (fail-closed) when applicable."""
    if sizing is None:
        return True, "spread_to_tp_skipped_no_sizing"
    risk_cfg = (settings or {}).get("trading", {}).get("risk", {}) if isinstance(settings, dict) else {}
    raw_cap = risk_cfg.get("max_spread_to_tp_ratio") if isinstance(risk_cfg, dict) else None
    is_council = is_macro_council_source(source_strategy_id, decision_source)
    if raw_cap is None and not is_council:
        return True, "spread_to_tp_not_configured"

    entry = getattr(sizing, "entry_price", None)
    tp = getattr(sizing, "take_profit", None)
    if entry is None or tp is None:
        if is_council:
            return False, "spread_to_tp_failed: missing entry_price or take_profit (fail-closed)"
        return True, "spread_to_tp_skipped_no_tp"
    try:
        entry_f = float(entry)
        tp_f = float(tp)
        tp_dist = abs(tp_f - entry_f)
    except TypeError, ValueError:
        return False, "spread_to_tp_failed: unparseable entry/tp (fail-closed)"
    if not math.isfinite(tp_dist) or tp_dist <= 0.0:
        return False, "spread_to_tp_failed: non-positive TP distance (fail-closed)"

    max_ratio = float(raw_cap) if raw_cap is not None else 0.06
    return validate_spread_to_tp_ratio(spread_cost=spread_cost, tp_distance=tp_dist, max_ratio=max_ratio)


def extract_analysis_strategy_slots(analysis: Any | None) -> tuple[str | None, str | None]:
    """Extract (source_strategy_id, decision_source) from an analysis object or dict."""
    if analysis is None:
        return None, None
    if isinstance(analysis, dict):
        strat = analysis.get("source_strategy_id")
        dec = analysis.get("decision_source")
    else:
        strat = getattr(analysis, "source_strategy_id", None)
        dec = getattr(analysis, "decision_source", None)
    return (str(strat) if strat else None), (str(dec) if dec else None)


def evaluate_min_rr_with_council(
    sizing: Any,
    analysis: Any | None,
    settings: dict[str, Any] | None,
) -> tuple[bool, str]:
    """Validate R:R ratio against global floor or server-derived EV-positive Council policy."""
    rr = getattr(sizing, "rr_ratio", None)
    if rr is None or not math.isfinite(rr) or rr <= 0:
        return (
            False,
            "Risk-to-reward ratio missing, non-finite, or non-positive; rejected by FR-4.1 fail-closed protection",
        )
    strat, dec = extract_analysis_strategy_slots(analysis)
    eff_slot = resolve_effective_strategy_slot(strat, dec) or strat
    sc = extract_macro_council_scorecard(analysis) if is_macro_council_source(strat, dec) else None
    live_wins = 0
    live_losses = 0
    prior_p = None
    if isinstance(sc, dict):
        prior_p = lookup_server_win_prob(sc.get("asset_class"), sc.get("archetype_id") or sc.get("archetype"))
        raw_w = sc.get("live_wins")
        raw_l = sc.get("live_losses")
        if (
            isinstance(raw_w, int)
            and not isinstance(raw_w, bool)
            and isinstance(raw_l, int)
            and not isinstance(raw_l, bool)
            and raw_w >= 0
            and raw_l >= 0
        ):
            live_wins, live_losses = raw_w, raw_l
        else:
            p_cnt = sc.get("precedents_count")
            p_wr = sc.get("precedents_win_rate")
            if (
                isinstance(p_cnt, int)
                and not isinstance(p_cnt, bool)
                and p_cnt > 0
                and isinstance(p_wr, (int, float))
                and not isinstance(p_wr, bool)
                and math.isfinite(float(p_wr))
                and 0.0 <= float(p_wr) <= 1.0
            ):
                live_wins = round(float(p_wr) * p_cnt)
                live_losses = max(0, p_cnt - live_wins)

    min_rr = float(
        resolve_effective_min_rr(
            settings,
            source_strategy_id=eff_slot,
            live_wins=live_wins,
            live_losses=live_losses,
            prior_prob=prior_p,
        )
    )
    if rr < min_rr:
        return False, f"Risk-to-reward ratio {rr:.2f} is below minimum requirement {min_rr:.2f}"
    if is_macro_council_source(strat, dec):
        if not isinstance(sc, dict):
            return False, "macro_regime_council requires macro_council_scorecard for EV R:R check (fail-closed)"
        ev_ok, ev_reason = validate_ev_positive_rr(
            entry_price=getattr(sizing, "entry_price", None),
            stop_loss=getattr(sizing, "stop_loss", None),
            take_profit=getattr(sizing, "take_profit", None),
            direction=getattr(sizing, "direction", None),
            spread_cost=0.0,
            asset_class=sc.get("asset_class"),
            archetype_id=sc.get("archetype_id") or sc.get("archetype"),
            settings=settings,
            source_strategy_id=eff_slot,
            live_wins=live_wins,
            live_losses=live_losses,
        )
        if not ev_ok:
            return False, ev_reason
    return True, f"rr_ratio={rr:.2f} >= {min_rr:.2f} (valid)"


def evaluate_paper_fallback_spread_to_tp(
    *,
    symbol: str,
    sizing: Any | None,
    settings: dict[str, Any] | None,
    source_strategy_id: str | None,
    decision_source: str | None,
    skip_reason: str,
) -> tuple[bool, str]:
    """Check paper-mode fallback spread/TP ratio for Council orders when broker feed is offline."""
    if sizing is not None and is_macro_council_source(source_strategy_id, decision_source):
        from monika.domain.execution.market_friction import default_friction_for_symbol
        from monika.domain.risk.instruments.instruments import get_instrument_spec

        spec = get_instrument_spec(symbol)
        if spec is None or spec.pip_size <= 0:
            return False, f"Paper spread-to-TP check failed: missing spec for {symbol} (fail-closed)"
        est_cost = float(default_friction_for_symbol(symbol)["spread_pips"]) * float(spec.pip_size)
        ok_r, msg_r = validate_council_spread_to_tp(
            spread_cost=est_cost,
            sizing=sizing,
            settings=settings,
            source_strategy_id=source_strategy_id,
            decision_source=decision_source,
        )
        if not ok_r:
            return False, msg_r
    return True, skip_reason
