"""Tier-0 Vectorized Multi-TF Opportunity Scanner with Spread-Survival & 9-Cluster Dedup."""

from __future__ import annotations

from collections.abc import Mapping, Sequence, Set as AbstractSet
import math
from typing import Any

from monika.application.analysis.calculators.causal_telemetry import (
    build_v6_bracket_options,
    coerce_ohlcv_bar_rows,
    compute_dxy_regime_metrics,
    compute_quantitative_checks,
    compute_timeframe_ssr_metrics,
    evaluate_anti_falling_knife_guard,
)
from monika.domain.execution.market_friction import default_friction_for_symbol
from monika.domain.market.currency_utils import get_symbol_currencies
from monika.domain.market.instrument_identity import canonical_symbol, resolve_instrument_identity
from monika.domain.market.universe_discovery import classify_macro_cluster
from monika.domain.ports.tool_market_store_port import ToolMarketStorePort

SUPPORTED_SCANNER_PROFILES: frozenset[str] = frozenset({"dual_tf_core", "all_4_multitf"})


def _resolve_spread_price(sym_meta: Mapping[str, Any], canon: str) -> float:
    raw_sp_price = sym_meta.get("spread_price")
    if isinstance(raw_sp_price, (int, float)) and math.isfinite(float(raw_sp_price)) and float(raw_sp_price) > 0.0:
        return float(raw_sp_price)
    raw_sp_pts = sym_meta.get("spread")
    raw_pt = sym_meta.get("point")
    if (
        isinstance(raw_sp_pts, (int, float))
        and isinstance(raw_pt, (int, float))
        and float(raw_sp_pts) > 0.0
        and float(raw_pt) > 0.0
    ):
        return float(raw_sp_pts) * float(raw_pt)
    pip_size = float(resolve_instrument_identity(canon).pip_size)
    friction = default_friction_for_symbol(canon)
    return float(friction["spread_pips"]) * pip_size


def _evaluate_candidate_signals(
    *,
    profile: str,
    h4_ssr: Mapping[str, Any],
    h1_ssr: Mapping[str, Any],
    d1_ssr: Mapping[str, Any] | None,
    q_checks: Mapping[str, Any],
) -> list[tuple[str, str, float]]:
    """Return list of ``(setup_name, direction, base_score)`` passing causal SSR thresholds."""
    signals: list[tuple[str, str, float]] = []
    h4_z = float(h4_ssr["z20"])
    h4_rsi = float(h4_ssr["rsi2"])
    h1_z = float(h1_ssr["z20"])
    h1_rsi = float(h1_ssr["rsi2"])
    h1_ibs = float(h1_ssr["ibs"])

    # Sleeve A: H4 V6 Exhaustion Flush + H1 stabilization
    if q_checks["h4_z20_oversold"] and h1_ibs >= 0.25 and q_checks["dxy_allows_long"]:
        score = min(100.0, 55.0 + abs(h4_z) * 12.0 + (20.0 - h4_rsi) * 0.6)
        signals.append(("H4_V6_FLUSH", "BUY", score))
    elif q_checks["h4_z20_overbought"] and h1_ibs <= 0.75 and q_checks["dxy_allows_short"]:
        score = min(100.0, 55.0 + abs(h4_z) * 12.0 + (h4_rsi - 80.0) * 0.6)
        signals.append(("H4_V6_FLUSH", "SELL", score))

    # Sleeve B: H1-H4 Synchronized Flush
    if q_checks["h1_flush_sync_buy"] and q_checks["dxy_allows_long"]:
        score = min(100.0, 60.0 + abs(h1_z) * 11.0 + (20.0 - h1_rsi) * 0.5)
        signals.append(("H1_H4_SYNC_FLUSH", "BUY", score))
    elif q_checks["h1_flush_sync_sell"] and q_checks["dxy_allows_short"]:
        score = min(100.0, 60.0 + abs(h1_z) * 11.0 + (h1_rsi - 80.0) * 0.5)
        signals.append(("H1_H4_SYNC_FLUSH", "SELL", score))

    if profile == "all_4_multitf":
        d1_z = float(d1_ssr["z20"]) if (d1_ssr is not None and d1_ssr.get("valid")) else 0.0
        # Sleeve C: D1 pullback alignment into H4/H1 dip or rip
        if d1_z >= 0.35 and h4_z <= -0.85 and h1_ibs >= 0.55 and q_checks["dxy_allows_long"]:
            signals.append(("D1_TREND_PB", "BUY", min(100.0, 50.0 + d1_z * 10.0 + abs(h4_z) * 10.0)))
        elif d1_z <= -0.35 and h4_z >= 0.85 and h1_ibs <= 0.45 and q_checks["dxy_allows_short"]:
            signals.append(("D1_TREND_PB", "SELL", min(100.0, 50.0 + abs(d1_z) * 10.0 + abs(h4_z) * 10.0)))

        # Sleeve D: Extreme H1 IBS liquidity sweep snapback
        if h1_z <= -1.65 and h1_ibs <= 0.20 and h4_rsi <= 35.0 and q_checks["dxy_allows_long"]:
            signals.append(("H1_IBS_SNAPBACK", "BUY", min(100.0, 52.0 + abs(h1_z) * 11.0)))
        elif h1_z >= 1.65 and h1_ibs >= 0.80 and h4_rsi >= 65.0 and q_checks["dxy_allows_short"]:
            signals.append(("H1_IBS_SNAPBACK", "SELL", min(100.0, 52.0 + abs(h1_z) * 11.0)))

    return signals


def scan_multitf_opportunities(
    *,
    universe: Sequence[str | Mapping[str, Any]],
    bars_by_symbol: Mapping[str, Mapping[str, Sequence[Mapping[str, Any]]]],
    dxy_bars: Sequence[Mapping[str, Any]] = (),
    profile: str = "dual_tf_core",
    max_spread_atr_ratio: float = 0.12,
    macro_crisis_veto: bool = False,
    blackout_symbols: AbstractSet[str] = frozenset(),
    max_per_cluster: int = 2,
    max_triage_cards: int = 24,
) -> dict[str, Any]:
    """Scan a multi-asset universe on closed bars, enforce spread & knife gates, and dedup by cluster."""
    eff_profile = str(profile or "dual_tf_core").strip().lower()
    if eff_profile not in SUPPORTED_SCANNER_PROFILES:
        raise ValueError(
            f"Unsupported scanner profile {profile!r}; expected one of {sorted(SUPPORTED_SCANNER_PROFILES)}"
        )

    eff_max_spread = float(max_spread_atr_ratio)
    if not math.isfinite(eff_max_spread) or eff_max_spread <= 0.0:
        raise ValueError("max_spread_atr_ratio must be positive finite")

    dxy_regime = compute_dxy_regime_metrics(dxy_bars) if dxy_bars else {"valid": False, "usd_polarity": "UNKNOWN"}
    blackout_norm = {canonical_symbol(s) for s in blackout_symbols}

    raw_candidates: list[dict[str, Any]] = []
    rejected: list[dict[str, str]] = []

    for entry in universe:
        sym_meta: Mapping[str, Any] = entry if isinstance(entry, Mapping) else {"symbol": str(entry)}
        raw_sym = str(sym_meta.get("symbol") or sym_meta.get("canonical") or "").strip()
        if not raw_sym:
            continue
        canon = canonical_symbol(str(sym_meta.get("canonical") or raw_sym))
        if canon in blackout_norm or raw_sym.upper() in blackout_norm:
            rejected.append({"symbol": raw_sym, "reason": "news_blackout"})
            continue

        tf_map = bars_by_symbol.get(raw_sym) or bars_by_symbol.get(canon) or {}
        h4_ssr = compute_timeframe_ssr_metrics(tf_map.get("H4", ()))
        h1_ssr = compute_timeframe_ssr_metrics(tf_map.get("H1", ()))
        if not h4_ssr["valid"] or not h1_ssr["valid"]:
            rejected.append({"symbol": raw_sym, "reason": "insufficient_bars"})
            continue

        h4_atr = h4_ssr.get("atr14")
        if h4_atr is None or float(h4_atr) <= 0.0:
            rejected.append({"symbol": raw_sym, "reason": "invalid_atr"})
            continue

        spread_price = _resolve_spread_price(sym_meta, canon)
        spread_atr_ratio = spread_price / (1.5 * float(h4_atr))
        if spread_atr_ratio > eff_max_spread:
            rejected.append({"symbol": raw_sym, "reason": "spread_exceeds_budget"})
            continue

        d1_bars = tf_map.get("D1", ())
        d1_ssr = compute_timeframe_ssr_metrics(d1_bars) if d1_bars else None
        knife = evaluate_anti_falling_knife_guard(
            h4_ssr=h4_ssr,
            h1_ssr=h1_ssr,
            d1_ssr=d1_ssr,
            macro_crisis_veto=macro_crisis_veto,
        )

        ccys = get_symbol_currencies(canon)
        is_usd_base = len(ccys) >= 1 and ccys[0] == "USD"
        is_usd_quote = len(ccys) >= 2 and ccys[1] == "USD"
        q_checks = compute_quantitative_checks(
            h4_ssr=h4_ssr,
            h1_ssr=h1_ssr,
            dxy_regime=dxy_regime,
            knife_guard=knife,
            symbol_is_usd_base=is_usd_base,
            symbol_is_usd_quote=is_usd_quote,
        )

        sigs = _evaluate_candidate_signals(
            profile=eff_profile,
            h4_ssr=h4_ssr,
            h1_ssr=h1_ssr,
            d1_ssr=d1_ssr,
            q_checks=q_checks,
        )
        valid_sigs = [
            (setup, direction, base_score)
            for setup, direction, base_score in sigs
            if (direction == "BUY" and knife["buy_clear"]) or (direction == "SELL" and knife["sell_clear"])
        ]
        if not valid_sigs:
            reason = "falling_knife_blocked" if sigs else "no_qualifying_setup"
            rejected.append({"symbol": raw_sym, "reason": reason})
            continue

        best_setup, best_dir, base_score = max(valid_sigs, key=lambda x: x[2])
        spread_headroom_bonus = max(0.0, (eff_max_spread - spread_atr_ratio) / eff_max_spread) * 15.0
        edge_score = round(min(100.0, base_score + spread_headroom_bonus), 2)

        px = float(h1_ssr["close"])
        brackets = build_v6_bracket_options(canon, px, float(h4_atr))
        if not brackets.get("valid"):
            rejected.append({"symbol": raw_sym, "reason": str(brackets.get("error") or "invalid_bracket")})
            continue
        bracket_key = "long_option_v7" if best_dir == "BUY" else "short_option_v7"
        cluster = str(sym_meta.get("cluster") or classify_macro_cluster(canon))

        raw_candidates.append(
            {
                "symbol": raw_sym,
                "canonical": canon,
                "cluster": cluster,
                "setup": best_setup,
                "direction": best_dir,
                "edge_score": edge_score,
                "h4_z20": h4_ssr["z20"],
                "h4_rsi2": h4_ssr["rsi2"],
                "h1_z20": h1_ssr["z20"],
                "h1_rsi2": h1_ssr["rsi2"],
                "h1_ibs": h1_ssr["ibs"],
                "h4_atr14": h4_atr,
                "spread_atr_pct": round(spread_atr_ratio * 100.0, 2),
                "dxy_polarity": dxy_regime.get("usd_polarity", "UNKNOWN"),
                "bracket": brackets[bracket_key],
            }
        )

    # 9-Cluster Macro Correlation Deduplication
    sorted_all = sorted(raw_candidates, key=lambda item: float(item["edge_score"]), reverse=True)
    cluster_counts: dict[str, int] = {}
    selected: list[dict[str, Any]] = []
    cap_per_cluster = max(1, int(max_per_cluster))
    cap_total = max(1, int(max_triage_cards))
    for card in sorted_all:
        cl = str(card["cluster"])
        if cluster_counts.get(cl, 0) >= cap_per_cluster:
            rejected.append({"symbol": str(card["symbol"]), "reason": f"cluster_dedup:{cl}"})
            continue
        cluster_counts[cl] = cluster_counts.get(cl, 0) + 1
        selected.append(card)
        if len(selected) >= cap_total:
            break

    return {
        "profile": eff_profile,
        "scanned_count": len(universe),
        "passed_count": len(selected),
        "candidates": selected,
        "rejected": rejected,
    }


async def load_and_scan_from_store(
    store: ToolMarketStorePort,
    *,
    tx: object,
    universe: Sequence[str | Mapping[str, Any]],
    profile: str = "dual_tf_core",
    max_spread_atr_ratio: float = 0.12,
    macro_crisis_veto: bool = False,
    blackout_symbols: AbstractSet[str] = frozenset(),
    max_per_cluster: int = 2,
    max_triage_cards: int = 24,
) -> dict[str, Any]:
    """Load recent H4/H1/D1 OHLCV bars via ``ToolMarketStorePort`` and run Tier-0 scan."""
    bars_by_symbol: dict[str, dict[str, Sequence[Mapping[str, Any]]]] = {}
    tfs = ("H4", "H1", "D1")
    for entry in universe:
        raw_sym = str(entry.get("symbol") if isinstance(entry, Mapping) else entry).strip()
        if not raw_sym or raw_sym in bars_by_symbol:
            continue
        tf_bucket: dict[str, Sequence[Mapping[str, Any]]] = {}
        for tf in tfs:
            rows = await store.list_ohlcv_bars(symbol=raw_sym, timeframe=tf, ascending=False, limit=40, tx=tx)
            tf_bucket[tf] = coerce_ohlcv_bar_rows(rows)
        bars_by_symbol[raw_sym] = tf_bucket

    return scan_multitf_opportunities(
        universe=universe,
        bars_by_symbol=bars_by_symbol,
        profile=profile,
        max_spread_atr_ratio=max_spread_atr_ratio,
        macro_crisis_veto=macro_crisis_veto,
        blackout_symbols=blackout_symbols,
        max_per_cluster=max_per_cluster,
        max_triage_cards=max_triage_cards,
    )


__all__ = [
    "SUPPORTED_SCANNER_PROFILES",
    "load_and_scan_from_store",
    "scan_multitf_opportunities",
]
