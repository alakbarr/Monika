"""Shared Council 5-Pillar Macro & TimesFM Context Builder for Stage 1 Global Brief."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
import logging
from typing import Any, Optional

from monika.application.analysis.calculators.macro_regime_grounding import compute_macro_regime_pillars
import monika.core.primitives.clock as clock
from monika.domain.ports.macro_data_port import get_macro_data_port
from monika.domain.ports.runtime_ports import get_timesfm_engine

logger = logging.getLogger("TradingAgent.CouncilMacroContext")

COUNCIL_ASSET_CLASSES: tuple[str, ...] = ("Indices", "Metals", "Energy", "Crypto", "FX_Crosses")

COUNCIL_PILLAR_REPRESENTATIVES: tuple[str, ...] = (
    "US500",
    "DE30",
    "JP225",
    "XAUUSD",
    "XTIUSD",
    "BTCUSD",
    "EURJPY",
    "GBPJPY",
)

COUNCIL_REPRESENTATIVE_BY_CLASS: dict[str, str] = {
    "Indices": "US500",
    "Metals": "XAUUSD",
    "Energy": "XTIUSD",
    "Crypto": "BTCUSD",
    "FX_Crosses": "EURJPY",
}

_COUNCIL_COT_CODES: dict[str, str] = {
    "Indices": "13874A",
    "Metals": "088691",
    "Energy": "067651",
}

_COUNCIL_METRIC_TYPES: list[str] = [
    "FED_NET_LIQUIDITY",
    "ICE_BOFA_HY_OAS",
    "HY_OAS",
    "OIL_IV",
    "YAHOO_VIX3M",
    "YAHOO_VVIX",
    "YAHOO_MOVE",
    "YAHOO_SPY",
    "YAHOO_TLT",
    "YAHOO_SMH",
    "YAHOO_GOLD_FUT",
    "YAHOO_SILVER_FUT",
    "YAHOO_COPPER_FUT",
    "GOLD_SILVER_RATIO",
    "COPPER_GOLD_RATIO",
]


def _compact_timesfm_entry(symbol: str, raw_fc: Mapping[str, Any]) -> dict[str, Any]:
    """Normalize a TimesFM forecast dict to JSON-serializable executive summary metrics."""
    exp_range = raw_fc.get("expected_range")
    q_skew = raw_fc.get("quantile_skew")
    vol_exp = raw_fc.get("volatility_expansion_ratio")
    gen_at = raw_fc.get("generated_at")
    return {
        "symbol": symbol,
        "timeframe": str(raw_fc.get("timeframe") or "H1"),
        "expected_range": round(float(exp_range), 4) if isinstance(exp_range, (int, float)) else None,
        "quantile_skew": round(float(q_skew), 4) if isinstance(q_skew, (int, float)) else None,
        "volatility_expansion_ratio": round(float(vol_exp), 3) if isinstance(vol_exp, (int, float)) else None,
        "generated_at": gen_at.isoformat() if isinstance(gen_at, datetime) else (str(gen_at) if gen_at else None),
    }


async def _collect_timesfm_matrix(
    session: Any,
    settings: Mapping[str, Any],
    *,
    symbols: tuple[str, ...],
    as_of: Optional[datetime],
) -> dict[str, dict[str, Any]]:
    """Query cached TimesFM H1 forecasts across Council representative instruments."""
    matrix: dict[str, dict[str, Any]] = {}
    tfm_cls = get_timesfm_engine()
    if tfm_cls is None:
        return matrix
    try:
        tfm_engine = tfm_cls(dict(settings))
    except Exception as err:
        logger.debug(f"TimesFM instantiation skipped for Council context: {err}")
        return matrix

    for sym in symbols:
        try:
            fc = await tfm_engine.get_latest_forecast(session, sym, timeframe="H1", max_age_hours=12.0, as_of=as_of)
            if isinstance(fc, Mapping) and not fc.get("is_fallback", False):
                matrix[sym] = _compact_timesfm_entry(sym, fc)
        except Exception as err:
            logger.debug(f"TimesFM context fetch skipped for {sym}: {err}")
    return matrix


async def build_council_macro_and_timesfm_context(
    session: Any,
    settings: Mapping[str, Any],
    *,
    as_of: Optional[datetime] = None,
) -> dict[str, Any]:
    """Compute 5-pillar deterministic macro regime telemetry and TimesFM forecasts."""
    now_utc = as_of or clock.now()
    if now_utc.tzinfo is None:
        now_utc = now_utc.replace(tzinfo=UTC)

    macro_data = get_macro_data_port(session)
    pillars_by_class: dict[str, dict[str, Any]] = {}

    if macro_data is not None:
        try:
            metrics = await macro_data.get_macro_metrics_by_type(
                _COUNCIL_METRIC_TYPES, per_type_limit=25, as_of=now_utc
            )
            vix_rows = await macro_data.get_vix_series(limit=20, as_of=now_utc)
            dxy_rows = await macro_data.get_latest_dxy(limit=20, as_of=now_utc)
            fg_rows = await macro_data.get_fear_greed_series(limit=10, as_of=now_utc)
            cot_by_class: dict[str, list[dict[str, Any]]] = {}
            for asset_class, cot_code in _COUNCIL_COT_CODES.items():
                cot_by_class[asset_class] = await macro_data.get_cot_reports(
                    cot_code, limit=4, as_of=now_utc, publication_lag_days=3
                )
            for asset_class in COUNCIL_ASSET_CLASSES:
                pillars_by_class[asset_class] = compute_macro_regime_pillars(
                    {
                        "metrics": metrics,
                        "vix": vix_rows,
                        "dxy": dxy_rows,
                        "fear_greed": fg_rows if asset_class == "Crypto" else [],
                        "cot": cot_by_class.get(asset_class, []),
                    },
                    asset_class=asset_class,
                )
        except Exception as err:
            logger.warning(f"Council 5-pillar macro context collection error (non-fatal): {err}")

    timesfm_matrix = await _collect_timesfm_matrix(
        session, settings, symbols=COUNCIL_PILLAR_REPRESENTATIVES, as_of=now_utc
    )
    from monika.core.config.risk_defaults import get_timesfm_config
    from monika.domain.risk.timesfm_math import compute_cross_asset_vol_shock_multiplier

    shock_cfg = get_timesfm_config(dict(settings)).get("vol_shock")
    bench_vrs = {
        sym: float(entry["volatility_expansion_ratio"])
        for sym, entry in timesfm_matrix.items()
        if isinstance(entry.get("volatility_expansion_ratio"), (int, float))
    }
    _sm, vol_shock_info = compute_cross_asset_vol_shock_multiplier(
        bench_vrs, shock_cfg if isinstance(shock_cfg, Mapping) else None
    )

    return {
        "generated_at_utc": now_utc.isoformat(),
        "council_macro_pillars": pillars_by_class,
        "timesfm_pillar_matrix": timesfm_matrix,
        "timesfm_vol_shock": vol_shock_info,
    }


def format_council_macro_context_text(ctx: Mapping[str, Any]) -> str:
    """Format Council 5-pillar grounding and Institutional English brief directive for Stage 1 LLM."""
    pillars = ctx.get("council_macro_pillars") or {}
    tfm = ctx.get("timesfm_pillar_matrix") or {}

    lines = [
        "",
        "--- HYBRID MACRO COUNCIL: INSTITUTIONAL GLOBAL MACRO BRIEF DIRECTIVE ---",
        "1. LANGUAGE & STYLE: Author the entire `content_markdown` memo and every structured rationale field "
        "(`macro_narrative`, `strongest_counter_thesis`, `regime_transition_trigger`, per-asset notes) in "
        "concise, institutional macro-desk ENGLISH (cross-asset PM style, exact basis points/levels, zero filler).",
        "2. DECOUPLED GOVERNANCE ROLE: Deterministic `macro_regime_council` executes independent EV/archetype "
        "signals from quantitative pillars + closed-bar technicals. This Global Macro Brief serves as the "
        "authoritative 3x/session (Asia / Europe / US) human intelligence dossier & macro regime ledger.",
        "3. ACTIVE 5-PILLAR COVERAGE: Ground `per_asset_macro_matrix` across active Council asset classes using "
        f"canonical representatives {', '.join(COUNCIL_PILLAR_REPRESENTATIVES)} alongside core FX pairs.",
    ]

    if isinstance(pillars, Mapping) and pillars:
        lines.append("")
        lines.append("[QUANTITATIVE 5-PILLAR TELEMETRY BY ASSET CLASS]:")
        for ac in COUNCIL_ASSET_CLASSES:
            p = pillars.get(ac)
            if not isinstance(p, Mapping):
                continue
            tw_tags = ", ".join(p.get("allowed_tw_tags") or []) or "NONE"
            rk_tags = ", ".join(p.get("allowed_rk_tags") or []) or "NONE"
            lines.append(
                f"  - {ac}: regime={p.get('macro_regime', 'NEUTRAL')} | "
                f"tw_score={p.get('macro_tailwind_score', 0)} [{tw_tags}] | "
                f"rk_score={p.get('macro_risk_score', 0)} [{rk_tags}] | "
                f"vix_spot={p.get('vix_spot', 'N/A')}"
            )

    if isinstance(tfm, Mapping) and tfm:
        lines.append("")
        lines.append("[TIMESFM 3.0 NEURAL H1 QUANTILE & VOLATILITY REGIME]:")
        for sym in COUNCIL_PILLAR_REPRESENTATIVES:
            entry = tfm.get(sym)
            if not isinstance(entry, Mapping):
                continue
            lines.append(
                f"  - {sym}: exp_range={entry.get('expected_range')} | "
                f"quantile_skew={entry.get('quantile_skew')} | "
                f"vol_expansion={entry.get('volatility_expansion_ratio')}"
            )
        vs = ctx.get("timesfm_vol_shock")
        if isinstance(vs, Mapping) and vs.get("active"):
            lines.append(
                f"  - VOL_SHOCK_INDEX: ACTIVE (median_vr={vs.get('median_vr')}, max_vr={vs.get('max_vr')}, "
                f"mult={vs.get('multiplier')})"
            )

    return "\n".join(lines)


def enrich_stage1_terminal_causal(data: Mapping[str, Any], terminal: dict[str, Any]) -> None:
    """Attach causal 4-quadrant 2s10s curve regime and DXY polarity telemetry onto Stage-1 terminal."""
    from monika.application.analysis.calculators.causal_telemetry import (
        classify_true_yield_curve_regime,
        compute_dxy_regime_metrics,
    )

    y_info = data.get("treasury_yields", {})
    y_dict = y_info.get("yields_by_tenor", {}) if isinstance(y_info, Mapping) else {}
    raw_2y = y_dict.get("2Y") if isinstance(y_dict, Mapping) else None
    raw_10y = y_dict.get("10Y") if isinstance(y_dict, Mapping) else None
    raw_30y = y_dict.get("30Y") if isinstance(y_dict, Mapping) else None
    s_2y: list[Any] = raw_2y if isinstance(raw_2y, list) else []
    s_10y: list[Any] = raw_10y if isinstance(raw_10y, list) else []
    s_30y: list[Any] = raw_30y if isinstance(raw_30y, list) else []
    us02y = s_2y[0].get("yield_pct") if s_2y and isinstance(s_2y[0], Mapping) else None
    us10y = s_10y[0].get("yield_pct") if s_10y and isinstance(s_10y[0], Mapping) else None
    us30y = s_30y[0].get("yield_pct") if s_30y and isinstance(s_30y[0], Mapping) else None

    pair_count = min(len(s_2y), len(s_10y))
    yield_points = [
        {"two_year": s_2y[idx].get("yield_pct"), "ten_year": s_10y[idx].get("yield_pct")}
        for idx in range(pair_count - 1, -1, -1)
        if isinstance(s_2y[idx], Mapping) and isinstance(s_10y[idx], Mapping)
    ]
    yc_causal = classify_true_yield_curve_regime(yield_points) if len(yield_points) >= 2 else {"regime": "UNKNOWN"}
    if yc_causal.get("regime") not in (None, "UNKNOWN"):
        terminal["_causal_yield_curve"] = yc_causal

    spread_str = "N/A"
    if us10y is not None and us02y is not None:
        spread_bps = round((float(us10y) - float(us02y)) * 100, 1)
        if yc_causal.get("regime") not in (None, "UNKNOWN"):
            slope_regime = f"{yc_causal['regime']} (dSpread={yc_causal.get('delta_spread_bps', 0.0):+.1f}bps)"
        else:
            slope_regime = "Positive Slope" if spread_bps > 0 else "Inverted Slope"
        spread_str = f"{spread_bps:+.1f} bps ({slope_regime})"

    terminal["treasury_curve_2s10s"] = (
        f"2Y={us02y or 'N/A'}% | 10Y={us10y or 'N/A'}% | 30Y={us30y or 'N/A'}% | Spread={spread_str}"
    )

    dxy_data = data.get("dxy", {})
    dxy_hist = dxy_data.get("history") if isinstance(dxy_data, Mapping) else None
    if isinstance(dxy_hist, list) and len(dxy_hist) >= 6:
        dxy_bars = [
            {
                "timestamp": row.get("record_date") or row.get("date") or idx,
                "open": row.get("close") or row.get("value"),
                "high": row.get("close") or row.get("value"),
                "low": row.get("close") or row.get("value"),
                "close": row.get("close") or row.get("value"),
            }
            for idx, row in enumerate(dxy_hist)
            if isinstance(row, Mapping)
        ]
        dxy_reg = compute_dxy_regime_metrics(dxy_bars)
        if dxy_reg.get("valid"):
            terminal["_causal_dxy_regime"] = dxy_reg
            terminal["dxy_regime_metrics"] = (
                f"polarity={dxy_reg['usd_polarity']} | z20={dxy_reg['dxy_z20']:+.2f} | "
                f"rsi2={dxy_reg['dxy_rsi2']:.1f} | roc5={dxy_reg['dxy_roc5_pct']:+.2f}%"
            )


__all__ = [
    "COUNCIL_ASSET_CLASSES",
    "COUNCIL_PILLAR_REPRESENTATIVES",
    "COUNCIL_REPRESENTATIVE_BY_CLASS",
    "build_council_macro_and_timesfm_context",
    "enrich_stage1_terminal_causal",
    "format_council_macro_context_text",
]
