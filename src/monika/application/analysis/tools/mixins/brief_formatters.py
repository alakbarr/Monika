# ==============================================================================
# File: application/analysis/tools/mixins/brief_formatters.py
# ==============================================================================

"""
Macro intelligence dossier formatters, regime sanitizers, FX matrix reconcilers,
and empirical priced-in score cappers for Stage 1 Fundamental Briefs.
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Dict, Optional, Set

from monika.application.analysis.tools.mixins.base import logger

VALID_MACRO_REGIMES: Set[str] = {
    "reflation",
    "stagflation",
    "disinflation",
    "goldilocks",
    "transition",
    "transitional",
    "mixed",
    "risk-on",
    "risk-off",
    "risk_on",
    "risk_off",
    "neutral",
    "ranging",
}

_REGIME_PUNCT_STRIP: str = " \t\n\r,.;:-_ /|[]{}\"'()"
_NARRATIVE_REGIME_KEYWORDS: tuple[tuple[str, str], ...] = (
    ("stagflation", "stagflation"),
    ("goldilocks", "goldilocks"),
    ("reflation", "reflation"),
    ("disinflation", "disinflation"),
    ("risk-off", "risk-off"),
    ("risk_off", "risk-off"),
    ("risk-on", "risk-on"),
    ("risk_on", "risk-on"),
)

STANDARD_FX_PAIRS_BASE_QUOTE: Dict[str, tuple[str, str]] = {
    "USDJPY": ("USD", "JPY"),
    "EURUSD": ("EUR", "USD"),
    "GBPUSD": ("GBP", "USD"),
    "AUDUSD": ("AUD", "USD"),
    "XAUUSD": ("XAU", "USD"),
    "BTCUSD": ("BTC", "USD"),
    "XTIUSD": ("OIL", "USD"),
    "XBRUSD": ("OIL", "USD"),
}
_FX_BASE_QUOTE = STANDARD_FX_PAIRS_BASE_QUOTE
_BIAS_TO_SIGN: Dict[str, int] = {
    "bullish": 1,
    "bearish": -1,
    "neutral": 0,
    "mixed": 0,
}


def sanitize_macro_regime(raw_regime: Any, macro_narrative: Optional[str] = None) -> str:
    """Strip punctuation (',.;:-_ /|[]{}\"\'()') from macro_regime; infer from narrative or default to 'transition' if invalid."""
    if isinstance(raw_regime, str):
        cleaned = raw_regime.strip(_REGIME_PUNCT_STRIP).lower()
        alpha_count = sum(1 for ch in cleaned if ch.isalpha())
        if len(cleaned) >= 3 and alpha_count >= 3:
            if (
                cleaned in VALID_MACRO_REGIMES
                or cleaned.replace("_", "-") in VALID_MACRO_REGIMES
                or cleaned.replace("-", "_") in VALID_MACRO_REGIMES
            ):
                return cleaned
            for kw, canonical in _NARRATIVE_REGIME_KEYWORDS:
                if kw in cleaned:
                    return canonical

    if isinstance(macro_narrative, str) and macro_narrative.strip():
        narr_lower = macro_narrative.lower()
        for kw, canonical in _NARRATIVE_REGIME_KEYWORDS:
            if kw in narr_lower:
                return canonical
        return "transitional"

    return "transition"


def _resolve_bias_sign(bias_str: str) -> Optional[int]:
    if bias_str in _BIAS_TO_SIGN:
        return _BIAS_TO_SIGN[bias_str]
    if "bull" in bias_str:
        return 1
    if "bear" in bias_str:
        return -1
    if "neut" in bias_str or "mix" in bias_str or "flat" in bias_str:
        return 0
    return None


def reconcile_fx_pair_macro_matrix(currency_bias: Any, per_asset_macro_matrix: Any) -> Dict[str, Any]:
    """Ensure FX pair directional_bias in per_asset_macro_matrix matches currency_bias[BASE] - currency_bias[QUOTE]."""
    matrix: Dict[str, Any] = dict(per_asset_macro_matrix) if isinstance(per_asset_macro_matrix, dict) else {}
    if not isinstance(currency_bias, dict):
        return matrix

    norm_cb: Dict[str, str] = {
        str(k).upper().strip(): str(v).lower().strip() for k, v in currency_bias.items() if k is not None
    }

    for pair, (base_ccy, quote_ccy) in STANDARD_FX_PAIRS_BASE_QUOTE.items():
        if pair not in matrix or not isinstance(matrix[pair], dict):
            continue
        if pair == "XAUUSD":
            if base_ccy not in norm_cb or quote_ccy not in norm_cb:
                continue
        elif base_ccy not in norm_cb and quote_ccy not in norm_cb:
            continue

        base_str = norm_cb.get(base_ccy, "neutral")
        quote_str = norm_cb.get(quote_ccy, "neutral")
        b_sign = _resolve_bias_sign(base_str)
        q_sign = _resolve_bias_sign(quote_str)
        if b_sign is None or q_sign is None:
            continue

        diff = b_sign - q_sign
        expected_direction: Optional[str] = None
        if diff > 0:
            expected_direction = "bullish"
        elif diff < 0:
            expected_direction = "bearish"

        if expected_direction is not None:
            orig_dir_raw = str(matrix[pair].get("directional_bias", "")).strip()
            current_dir = orig_dir_raw.lower()
            if expected_direction[:4] not in current_dir:
                logger.info(
                    f"[AlgebraicFXReconciliation] Reconciled {pair} directional_bias "
                    f"from '{current_dir}' to '{expected_direction}' ({base_ccy}={base_str}, {quote_ccy}={quote_str})."
                )
                matrix[pair]["directional_bias"] = (
                    expected_direction.upper() if (orig_dir_raw and orig_dir_raw.isupper()) else expected_direction
                )
                reconcile_note = f"[AUTO-RECONCILED: {base_ccy}={base_str} vs {quote_ccy}={quote_str} -> {pair}={expected_direction}]"
                existing_kd = matrix[pair].get("key_driver")
                if isinstance(existing_kd, str) and existing_kd.strip():
                    if "[AUTO-RECONCILED:" not in existing_kd:
                        matrix[pair]["key_driver"] = f"{existing_kd.strip()} {reconcile_note}"
                else:
                    matrix[pair]["key_driver"] = reconcile_note
                existing_sd = matrix[pair].get("structural_driver")
                if isinstance(existing_sd, str) and existing_sd.strip() and "[AUTO-RECONCILED:" not in existing_sd:
                    matrix[pair]["structural_driver"] = f"{existing_sd.strip()} {reconcile_note}"
    return matrix


def _extract_priced_in_baseline_score(automated_priced_in: Any, sym: Optional[str] = None) -> Optional[int]:
    """Extract numeric baseline score from automated_priced_in structure."""
    if isinstance(automated_priced_in, bool) or automated_priced_in is None:
        return None
    if isinstance(automated_priced_in, (int, float)):
        return int(automated_priced_in)
    if isinstance(automated_priced_in, dict):
        if sym and sym in automated_priced_in:
            sym_entry = automated_priced_in[sym]
            if isinstance(sym_entry, (int, float)) and not isinstance(sym_entry, bool):
                return int(sym_entry)
            if isinstance(sym_entry, dict):
                for key in ("total_score", "total_auto", "score", "baseline"):
                    val = sym_entry.get(key)
                    if isinstance(val, (int, float)) and not isinstance(val, bool):
                        return int(val)
        for key in ("total_score", "total_auto", "score", "baseline"):
            val = automated_priced_in.get(key)
            if isinstance(val, (int, float)) and not isinstance(val, bool):
                return int(val)
    return None


def cap_empirical_priced_in_scores(
    asset_priced_in_scores: Any,
    automated_priced_in: Any,
    has_imminent_high_impact: bool = False,
) -> Dict[str, int]:
    """Cap asset_priced_in_scores[sym] to min(submitted_score, baseline + 2) when baseline <= 4 and no imminent event."""
    scores: Dict[str, int] = dict(asset_priced_in_scores) if isinstance(asset_priced_in_scores, dict) else {}
    if not scores or has_imminent_high_impact:
        return scores
    if not isinstance(automated_priced_in, (dict, int, float)) or isinstance(automated_priced_in, bool):
        return scores

    for sym, submitted_val in list(scores.items()):
        baseline_val = _extract_priced_in_baseline_score(automated_priced_in, sym=sym)
        if baseline_val is not None and baseline_val <= 4:
            try:
                sub_int = int(submitted_val)
                capped = min(sub_int, int(baseline_val) + 2)
                if capped != sub_int:
                    logger.info(
                        f"[EmpiricalPricedInCap] Capped {sym} priced_in_score from {sub_int} to {capped} "
                        f"(automated baseline={baseline_val})."
                    )
                scores[sym] = capped
            except (ValueError, TypeError) as exc:
                logger.debug("Skipping non-numeric baseline score for %s: %s", sym, exc)
    return scores


def format_macro_intelligence_dossier(inp: dict, now: datetime, valid_until: Optional[datetime] = None) -> str:
    """
    Synthesizes a complete, institutional Macro Intelligence Dossier for storage in
    FundamentalBrief.content_markdown, presenting all Stage 1 dimensions clearly for
    the Dashboard (BriefTab) and Telegram (/brief).
    """
    ts_str = now.strftime("%Y-%m-%d %H:%M UTC")
    valid_str = valid_until.strftime("%Y-%m-%d %H:%M UTC") if valid_until else "12 hours"
    regime = (
        sanitize_macro_regime(inp.get("macro_regime", "mixed"), inp.get("macro_narrative")).upper().replace("-", "_")
    )
    sentiment = str(inp.get("risk_sentiment", "mixed")).upper()
    conf = float(inp.get("confidence", 0.5) or 0.5)
    conf_str = f"{conf:.0%}"
    liquidity = str(inp.get("systemic_liquidity_trend", "neutral") or "neutral").upper()
    yield_curve = str(inp.get("yield_curve_regime", "neutral") or "neutral").upper()

    doc = [
        "# 🏛️ MONIKA MACRO INTELLIGENCE DOSSIER // STAGE 1 BRIEF",
        f"**Session Timestamp**: `{ts_str}` | **Validity**: Until `{valid_str}`",
        f"**Macro Regime**: `{regime}` | **Risk Sentiment**: `{sentiment}` | **Overall Confidence**: `{conf_str}`",
        f"**Systemic Net Liquidity**: `{liquidity}` | **Yield Curve Regime**: `{yield_curve}`",
        "",
        "---",
        "",
        "## 1. Executive Macroeconomic Narrative & Causality Transmission",
        (inp.get("macro_narrative") or "(No narrative recorded)").strip(),
        "",
        "---",
        "",
    ]

    bias_map = inp.get("currency_bias") or {}
    conf_map = inp.get("currency_confidence") or {}
    inval_map = inp.get("invalidation_conditions") or {}
    if bias_map and isinstance(bias_map, dict):
        doc.append("## 2. Currency Bias & Attractiveness Matrix")
        doc.append("| Currency | Directional Bias | Confidence | Invalidation Trigger Level |")
        doc.append("| :--- | :---: | :---: | :--- |")
        priority_order = ["USD", "EUR", "GBP", "JPY", "AUD", "XAU", "OIL", "BTC"]
        seen_ccy = set()
        for ccy in priority_order:
            if ccy in bias_map:
                seen_ccy.add(ccy)
                b_val = str(bias_map[ccy]).upper()
                c_val = f"{float(conf_map.get(ccy, conf)):.0%}" if ccy in conf_map else "N/A"
                i_val = str(inval_map.get(ccy, "-"))
                doc.append(f"| **{ccy}** | `{b_val}` | {c_val} | {i_val} |")
        for ccy, b in bias_map.items():
            if ccy not in seen_ccy:
                b_val = str(b).upper()
                c_val = f"{float(conf_map.get(ccy, conf)):.0%}" if ccy in conf_map else "N/A"
                i_val = str(inval_map.get(ccy, "-"))
                doc.append(f"| **{ccy}** | `{b_val}` | {c_val} | {i_val} |")
        doc.append("")
        doc.append("---")
        doc.append("")

    matrix = inp.get("per_asset_macro_matrix") or {}
    pi_scores = inp.get("asset_priced_in_scores") or {}
    if matrix and isinstance(matrix, dict):
        doc.append("## 3. Per-Asset Macro Transmission Matrix")
        doc.append("| Asset | Bias | Priced-In | Structural Driver | Tactical Catalyst | Invalidation Level |")
        doc.append("| :--- | :---: | :---: | :--- | :--- | :--- |")
        for sym, item in matrix.items():
            if isinstance(item, dict):
                d_bias = str(item.get("directional_bias", "neutral")).upper()
                pi_s = f"{pi_scores.get(sym)}/10" if sym in pi_scores else "-"
                struct = str(item.get("structural_driver", "-"))
                tact = str(item.get("tactical_catalyst", "-"))
                inval = str(item.get("invalidation_level", "-"))
                doc.append(f"| **{sym}** | `{d_bias}` | {pi_s} | {struct} | {tact} | {inval} |")
        doc.append("")
        doc.append("---")
        doc.append("")

    priced_in = inp.get("priced_in_assessment") or {}
    if priced_in and isinstance(priced_in, dict):
        doc.append("## 4. Market Pricing, Expectations & Positioning")
        if priced_in.get("dominant_driver"):
            doc.append(f"- **Dominant Market Driver**: {priced_in['dominant_driver']}")
        p_score = priced_in.get("priced_in_score", "N/A")
        stn_risk = str(priced_in.get("sell_the_news_risk", "N/A")).upper()
        doc.append(f"- **Priced-In Composite**: `{p_score}/10` | **Sell-The-News Exhaustion Risk**: `{stn_risk}`")
        if priced_in.get("fedwatch_shift_summary"):
            doc.append(f"- **FedWatch Trajectory Shift**: {priced_in['fedwatch_shift_summary']}")
        cot_p = priced_in.get("cot_positioning_percentile")
        ret_p = priced_in.get("retail_sentiment_percentile")
        if cot_p is not None or ret_p is not None:
            doc.append(
                f"- **Positioning Percentiles**: COT Non-Commercial: `{cot_p if cot_p is not None else 'N/A'}%` | "
                f"Retail Sentiment: `{ret_p if ret_p is not None else 'N/A'}%`"
            )
        if priced_in.get("upcoming_event_context"):
            doc.append(f"- **Upcoming Catalyst Context**: {priced_in['upcoming_event_context']}")
        doc.append("")
        doc.append("---")
        doc.append("")

    counter_thesis = inp.get("strongest_counter_thesis")
    if counter_thesis:
        doc.append("## 5. Strongest Counter-Thesis & Falsification Conditions")
        doc.append(f"> ⚠️ **Falsification Argument**:  \n> {str(counter_thesis).strip()}")
        doc.append("")

    return "\n".join(doc)
