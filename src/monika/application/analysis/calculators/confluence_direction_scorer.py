"""Per-direction confluence scoring helper extracted from confluence_calculator."""

from datetime import datetime, timezone
import json
import logging
import re as _re
from collections.abc import Mapping
from typing import Any, Callable, Optional

import monika.core.primitives.clock as clock

logger = logging.getLogger("TradingAgent.ConfluenceCalculator")


def _extract_attr_or_key(obj: Any, *keys: str, default: Any = "") -> Any:
    for key in keys:
        if isinstance(obj, dict):
            val = obj.get(key)
        else:
            val = getattr(obj, key, None)
        if val not in (None, ""):
            return val
    return default


def _score_sweep_and_quant_anchor(
    sweep_result: Mapping[str, Any], quant_signals: Any, test_dir: str
) -> tuple[int, bool, float, float]:
    score = 0
    has_anchor = False
    if sweep_result.get("structure_confirmed") and str(sweep_result.get("valid_for_direction", "")).lower() == test_dir:
        score += 2
        has_anchor = True

    opp_dir = "sell" if test_dir == "buy" else "buy"
    best_dir_quant = 0.0
    best_opp_quant = 0.0
    if quant_signals:
        for s in quant_signals:
            if not getattr(s, "valid", False):
                continue
            s_dir = str(getattr(s, "direction", "")).lower()
            s_conf = max(float(getattr(s, "edge_strength", 0.0) or 0.0), float(getattr(s, "confidence", 0.0) or 0.0))
            if s_dir == test_dir and s_conf > best_dir_quant:
                best_dir_quant = s_conf
            elif s_dir == opp_dir and s_conf > best_opp_quant:
                best_opp_quant = s_conf
        if best_dir_quant >= 0.50 and best_dir_quant >= best_opp_quant:
            score += 2
            has_anchor = True
    return score, has_anchor, best_dir_quant, best_opp_quant


def _score_rsi_and_session(rsi_val: Any, test_dir: str, as_of: Optional[datetime]) -> tuple[int, int, bool, list[str]]:
    score = 0
    context_bonus = 0
    has_anchor = False
    issues: list[str] = []
    if rsi_val is not None:
        if 40 <= rsi_val <= 60:
            context_bonus += 1
        elif (test_dir == "buy" and (rsi_val < 30 or 60 < rsi_val <= 68)) or (
            test_dir == "sell" and (rsi_val > 70 or 32 <= rsi_val < 40)
        ):
            score += 1
            has_anchor = True
        elif test_dir == "buy" and rsi_val > 70:
            issues.append(f"RSI overbought at {rsi_val:.1f} for BUY setup — invalidates rsi_neutral factor")
        elif test_dir == "sell" and rsi_val < 30:
            issues.append(f"RSI oversold at {rsi_val:.1f} for SELL setup — invalidates rsi_neutral factor")

    eval_time = as_of or clock.now()
    decimal_hour = eval_time.hour + eval_time.minute / 60
    if 8.0 <= decimal_hour < 11.0 or 13.0 <= decimal_hour < 16.0:
        context_bonus += 1
    return score, context_bonus, has_anchor, issues


def _score_rr_and_adr(
    test_entry: Any,
    test_sl: Any,
    test_tp: Any,
    atr_val: float,
    min_rr_ratio: float,
    intraday_min_sl_atr_mult: float,
    risk_cfg: Any,
    adr_ctx: Any,
) -> tuple[int, list[str]]:
    if not (test_entry and test_sl and test_tp):
        return 0, []
    score = 0
    issues: list[str] = []
    sl_dist = abs(test_entry - test_sl)
    tp_dist = abs(test_entry - test_tp)
    if sl_dist > 0:
        rr = tp_dist / sl_dist
        if rr >= min_rr_ratio:
            score += 1
        elif rr < min_rr_ratio * 0.8:
            issues.append(f"R:R ratio too low: {rr:.2f} (minimum {min_rr_ratio:.1f} required)")
    if atr_val > 0:
        sl_atr_ratio = sl_dist / atr_val
        if sl_atr_ratio < intraday_min_sl_atr_mult * 0.7:
            issues.append(f"SL too tight: {sl_atr_ratio:.2f}x ATR (minimum {intraday_min_sl_atr_mult}x required).")
        elif sl_atr_ratio < intraday_min_sl_atr_mult:
            issues.append(f"SL marginally tight: {sl_atr_ratio:.2f}x ATR.")
    if adr_ctx and "error" not in adr_ctx:
        tp_band_min = adr_ctx["target_tp_min_distance"]
        tp_band_max = adr_ctx["target_tp_max_distance"]
        sl_adr_max = adr_ctx["target_sl_max_distance"]
        if tp_dist < tp_band_min * 0.9:
            tp_min_lbl = float(risk_cfg.get("intraday_tp_min_adr_pct", 0.40)) * 100.0
            issues.append(
                f"TP below intraday-range target band ({tp_dist:.5f} < {tp_band_min:.5f}, {tp_min_lbl:.0f}% ADR)."
            )
        elif tp_dist > tp_band_max * 1.1:
            tp_max_lbl = float(risk_cfg.get("intraday_tp_max_adr_pct", 0.90)) * 100.0
            issues.append(
                f"TP above intraday-range target band ({tp_dist:.5f} > {tp_band_max:.5f}, {tp_max_lbl:.0f}% ADR)."
            )
        else:
            score += 1
        if sl_dist > sl_adr_max * 1.1:
            sl_pct_lbl = float(risk_cfg.get("intraday_max_sl_adr_pct", 0.75)) * 100.0
            issues.append(f"SL exceeds intraday-range max ({sl_dist:.5f} > {sl_adr_max:.5f}, {sl_pct_lbl:.0f}% ADR).")
    return score, issues


def _score_h4_d1_structure(h4_breaks: Any, d1_breaks: Any, test_direction: str) -> tuple[int, bool, bool, bool, bool]:
    h4_dir = str(_extract_attr_or_key(h4_breaks, "direction") if h4_breaks else "").lower()
    d1_dir = str(_extract_attr_or_key(d1_breaks, "direction") if d1_breaks else "").lower()
    h4_aligned = (test_direction == "buy" and h4_dir == "bullish") or (test_direction == "sell" and h4_dir == "bearish")
    h4_opposed = (test_direction == "buy" and h4_dir == "bearish") or (test_direction == "sell" and h4_dir == "bullish")
    d1_aligned = (test_direction == "buy" and d1_dir == "bullish") or (test_direction == "sell" and d1_dir == "bearish")
    score = 0
    has_anchor = False
    if h4_aligned:
        score += 2
        has_anchor = True
    if d1_aligned and not h4_opposed:
        score += 1 if h4_aligned else 2
        has_anchor = True
    return score, has_anchor, h4_aligned, h4_opposed, d1_aligned


def _is_entry_near_zones(
    items: Any,
    test_entry: Any,
    margin: float,
    test_direction: Optional[str],
    low_keys: tuple[str, ...],
    high_keys: tuple[str, ...],
    *,
    require_positive: bool = False,
) -> bool:
    for item in items:
        if test_direction is not None:
            z_dir = str(_extract_attr_or_key(item, "direction", "type")).lower()
            if not ((test_direction == "buy" and "bull" in z_dir) or (test_direction == "sell" and "bear" in z_dir)):
                continue
        low_v = float(_extract_attr_or_key(item, *low_keys, default=0.0) or 0.0)
        high_v = float(_extract_attr_or_key(item, *high_keys, default=0.0) or 0.0)
        if require_positive and (low_v <= 0 or high_v <= 0):
            continue
        if low_v - margin <= test_entry <= high_v + margin:
            return True
    return False


def _score_fvg_ob_sr(
    test_entry: Any, atr_val: float, test_direction: str, fvgs: Any, obs: Any, sr_zones: Any
) -> tuple[int, bool, bool, bool, bool]:
    if not (test_entry and atr_val > 0):
        return 0, False, False, False, False
    proximity = atr_val * 0.5
    near_fvg = _is_entry_near_zones(
        fvgs, test_entry, proximity, test_direction, ("gap_low", "price_low"), ("gap_high", "price_high")
    )
    near_ob = _is_entry_near_zones(obs, test_entry, proximity, test_direction, ("price_low",), ("price_high",))
    if not near_fvg and not near_ob:
        logger.debug(f"Entry {test_entry} not near any aligned H4 FVG or Order Block (optional confluence).")
    near_sr = _is_entry_near_zones(
        sr_zones, test_entry, atr_val * 0.25, None, ("price_low",), ("price_high",), require_positive=True
    )
    score = (2 if near_fvg else 0) + (2 if near_ob else 0) + (1 if near_sr else 0)
    return score, near_fvg or near_ob or near_sr, near_fvg, near_ob, near_sr


def _score_ote_bonus(
    test_entry: Any, test_direction: str, recent_swings: Any, as_of: Optional[datetime]
) -> tuple[int, bool]:
    if not (test_entry and len(recent_swings) >= 2):
        return 0, False
    s1, s2 = recent_swings[0], recent_swings[1]
    s1_type = s1.get("type") if isinstance(s1, dict) else getattr(s1, "type", None)
    s2_type = s2.get("type") if isinstance(s2, dict) else getattr(s2, "type", None)
    if s1_type is None or s2_type is None or s1_type == s2_type:
        return 0, False
    now_utc = as_of or clock.now()
    if now_utc.tzinfo is None:
        now_utc = now_utc.replace(tzinfo=timezone.utc)
    s1_ts_raw = s1.get("timestamp") if isinstance(s1, dict) else getattr(s1, "timestamp", None)
    s2_ts_raw = s2.get("timestamp") if isinstance(s2, dict) else getattr(s2, "timestamp", None)
    if not (isinstance(s1_ts_raw, datetime) and isinstance(s2_ts_raw, datetime)):
        return 0, False
    s1_ts = s1_ts_raw.replace(tzinfo=timezone.utc) if s1_ts_raw.tzinfo is None else s1_ts_raw
    s2_ts = s2_ts_raw.replace(tzinfo=timezone.utc) if s2_ts_raw.tzinfo is None else s2_ts_raw
    if (now_utc - s1_ts).days > 14 or (now_utc - s2_ts).days > 14:
        return 0, False
    p1 = float(s1.get("price", 0.0) if isinstance(s1, dict) else getattr(s1, "price", 0.0))
    p2 = float(s2.get("price", 0.0) if isinstance(s2, dict) else getattr(s2, "price", 0.0))
    high, low = max(p1, p2), min(p1, p2)
    swing_range = high - low
    if swing_range <= 0:
        return 0, False
    fib = (high - test_entry) / swing_range if test_direction == "buy" else (test_entry - low) / swing_range
    if 0.618 <= fib <= 0.786:
        return 1, True
    return 0, False


def _score_breakout_and_momentum(
    test_dir: str,
    test_entry: Any,
    recent_h4_bars: Any,
    ema20_val: Any,
    ema50_val: Any,
    rsi_val: Any,
    h4_aligned: bool,
    h4_opposed: bool,
    d1_aligned: bool,
    zone_state: tuple[bool, bool, bool, bool],
    confluence_factors: Any,
    is_prehoc: bool,
) -> tuple[int, bool, list[str]]:
    near_fvg, near_ob, near_sr, in_ote = zone_state
    breakout_ok = False
    volume_ok = False
    if recent_h4_bars and len(recent_h4_bars) >= 5 and test_entry:
        prior_bars = recent_h4_bars[1:]
        allow_d1 = bool(confluence_factors) and not h4_opposed
        if test_dir == "buy" and (
            test_entry >= max(float(b["high"]) for b in prior_bars) or h4_aligned or (allow_d1 and d1_aligned)
        ):
            breakout_ok = True
        elif test_dir == "sell" and (
            test_entry <= min(float(b["low"]) for b in prior_bars) or h4_aligned or (allow_d1 and d1_aligned)
        ):
            breakout_ok = True
        vols = [float(b.get("volume", 0.0) or 0.0) for b in recent_h4_bars]
        mean_prior_vol = sum(vols[1:]) / len(vols[1:]) if vols[1:] else 0.0
        volume_ok = mean_prior_vol > 0 and (vols[0] / mean_prior_vol) >= 1.15

    trend_ok = False
    if ema20_val is not None and ema50_val is not None:
        trend_ok = (
            test_dir == "buy"
            and (ema20_val >= ema50_val or (bool(test_entry) and test_entry >= max(ema20_val, ema50_val)))
        ) or (
            test_dir == "sell"
            and (ema20_val <= ema50_val or (bool(test_entry) and test_entry <= min(ema20_val, ema50_val)))
        )
    elif h4_aligned or (d1_aligned and not h4_opposed):
        trend_ok = True

    momentum_ok = rsi_val is not None and (
        (test_dir == "buy" and rsi_val >= 55.0) or (test_dir == "sell" and rsi_val <= 45.0)
    )
    zone_anchored = bool(near_fvg or near_ob or near_sr or in_ote)
    dir_volume_ok = volume_ok and (breakout_ok or trend_ok or momentum_ok)
    issues: list[str] = []
    score = 0
    has_anchor = False

    if confluence_factors:
        checks = (
            (
                "breakout_expansion",
                breakout_ok,
                2,
                f"breakout_expansion factor claimed but entry {test_entry} does not breach recent 20-period swing high/low",
            ),
            (
                "volume_expansion",
                dir_volume_ok,
                2,
                "volume_expansion factor claimed without directional confirmation or RVOL >= 1.15x average volume",
            ),
            (
                "trend_continuation",
                trend_ok,
                2,
                "trend_continuation factor claimed but EMA/D1 structure does not confirm trend",
            ),
            (
                "momentum_expansion",
                momentum_ok,
                1,
                f"momentum_expansion factor claimed but RSI={rsi_val} does not indicate momentum expansion",
            ),
        )
        for key, passed, pts, err_msg in checks:
            if key in confluence_factors:
                if passed:
                    score += pts
                    has_anchor = True
                elif not zone_anchored:
                    issues.append(err_msg)
        return score, has_anchor, issues

    zone_pts = (2 if near_fvg else 0) + (2 if near_ob else 0) + (1 if near_sr else 0) + (1 if in_ote else 0)
    breakout_pts = (
        (2 if breakout_ok else 0) + (2 if dir_volume_ok else 0) + (2 if trend_ok else 0) + (1 if momentum_ok else 0)
    )
    target_pts = (
        max(breakout_pts, min(6, zone_pts + (2 if trend_ok else 0) + (1 if momentum_ok else 0)))
        if is_prehoc
        else breakout_pts
    )
    if target_pts > zone_pts:
        return target_pts - zone_pts, True, issues
    return 0, False, issues


def _bias_tier_score(label: str) -> int:
    if "strong_bull" in label:
        return 2
    if "bull" in label:
        return 1
    if "strong_bear" in label:
        return -2
    if "bear" in label:
        return -1
    return 0


def _score_fundamental_brief(brief: Any, symbol: str, test_direction: str) -> tuple[int, bool]:
    brief_json = brief.get("structured_json") if isinstance(brief, dict) else getattr(brief, "structured_json", None)
    if not (brief and brief_json):
        return 0, False
    try:
        b_data = json.loads(brief_json)
        clean_sym = _re.sub(r"[^A-Z]", "", symbol.upper())
        matrix = b_data.get("per_asset_macro_matrix", {})
        asset_entry = matrix.get(clean_sym) or matrix.get(symbol.upper())
        asset_bias = str(asset_entry.get("directional_bias", "")).lower() if isinstance(asset_entry, dict) else ""
        if asset_bias:
            target = "bullish" if test_direction == "buy" else "bearish"
            if target in asset_bias:
                return (3 if "strong" in asset_bias else 2), True
            return 0, False

        c_bias = b_data.get("currency_bias", {})
        base, quote = clean_sym[:3], clean_sym[3:6]
        base_alias = "OIL" if base in ("XTI", "XBR") else ("GOLD" if base == "XAU" else base)
        base_bias = str(c_bias.get(base, "") or c_bias.get(base_alias, "")).lower()
        quote_bias = str(c_bias.get(quote, "")).lower()
        net_diff = _bias_tier_score(base_bias) - _bias_tier_score(quote_bias)
        aligned_diff = net_diff if test_direction == "buy" else -net_diff
        if aligned_diff >= 2:
            return 3, True
        if aligned_diff >= 1:
            return 2, True
    except Exception as exc:
        logger.debug("ConfluenceScorer brief currency bias parsing skipped: %s", exc)
    return 0, False


def _score_macro_micro_and_pattern(
    vix_row: Any,
    brief: Any,
    symbol: str,
    test_direction: str,
    dxy_trend: Any,
    cot_alignment_val: Any,
    of_data: Any,
    pattern_row: Any,
) -> tuple[int, int, bool, list[str]]:
    score, brief_anchor = _score_fundamental_brief(brief, symbol, test_direction)
    context_bonus = 0
    has_anchor = brief_anchor
    issues: list[str] = []

    if vix_row:
        vix_close = float(vix_row["close"])
        if vix_close < 20:
            context_bonus += 1
        elif vix_close >= 30:
            issues.append(f"VIX={vix_close:.1f} >= 30 (system-level pause threshold).")

    is_usd_base, is_usd_quote = symbol.startswith("USD"), symbol.endswith("USD")
    dxy_ok = (
        dxy_trend == "strengthening"
        and ((test_direction == "buy" and is_usd_base) or (test_direction == "sell" and is_usd_quote))
    ) or (
        dxy_trend == "weakening"
        and ((test_direction == "buy" and is_usd_quote) or (test_direction == "sell" and is_usd_base))
    )
    if dxy_ok:
        score += 1
        has_anchor = True

    if cot_alignment_val is not None and (
        (test_direction == "buy" and cot_alignment_val == -1) or (test_direction == "sell" and cot_alignment_val == 1)
    ):
        score += 1
        has_anchor = True

    if of_data:
        vpin_val = of_data.get("vpin")
        if vpin_val is not None:
            if vpin_val < 0.50:
                context_bonus += 1
            elif vpin_val > 0.70:
                score -= 1
                issues.append(f"Toxic informed flow (VPIN={vpin_val:.2f} > 0.70)")
        else:
            bias = str(of_data.get("bias", "")).lower()
            if (test_direction == "buy" and "bull" in bias) or (test_direction == "sell" and "bear" in bias):
                score += 1
                has_anchor = True

    if pattern_row and pattern_row.get("confidence", "") in ("high", "medium"):
        p_bias = pattern_row.get("overall_bias", "neutral")
        if (test_direction == "buy" and p_bias == "bullish") or (test_direction == "sell" and p_bias == "bearish"):
            score += 1
            has_anchor = True

    return score, context_bonus, has_anchor, issues


def _score_workspace_alignment(ws_eval_result: Any, test_direction: str) -> tuple[int, bool, list[str]]:
    if not ws_eval_result:
        return 0, False, []
    try:
        overall = ws_eval_result.get("overall", {})
        ws_bias = str(overall.get("bias", "NEUTRAL")).upper()
        total_dir = int(overall.get("bullish_count", 0)) + int(overall.get("bearish_count", 0))
        align_pct = float(overall.get("alignment_pct", 0.0))
        dir_test = str(test_direction or "").strip().upper()
        if total_dir >= 2 and ws_bias in ("BULLISH", "BEARISH"):
            expected_bias = "BULLISH" if dir_test == "BUY" else "BEARISH"
            if ws_bias == expected_bias:
                if total_dir >= 3 and align_pct >= 75.0:
                    return 2, True, [f"User Chart Workspace Strong Alignment ({ws_bias} {align_pct:.0f}%)"]
                if align_pct >= 60.0:
                    return 1, True, [f"User Chart Workspace Alignment ({ws_bias} {align_pct:.0f}%)"]
            elif total_dir >= 3 and align_pct >= 75.0:
                return -1, False, [f"User Chart Workspace Divergence ({ws_bias} {align_pct:.0f}% opposes {dir_test})"]
    except Exception as e:
        logger.debug(f"Workspace alignment evaluation error: {e}")
    return 0, False, []


def _score_specialist_synergy(
    specialist_biases: Any,
    settings: Any,
    adr_ctx: Any,
    cot_alignment_val: Any,
    test_direction: str,
    confluence_factors: Any,
    has_anchor: bool,
) -> tuple[int, bool, list[str]]:
    raw_spec = specialist_biases or (settings.get("specialist_biases") if isinstance(settings, dict) else None)
    if isinstance(raw_spec, dict) and raw_spec:
        from monika.application.analysis.stages.per_asset.specialist_helpers import compute_specialist_consensus_summary

        if any(k in raw_spec for k in ("technical", "macro", "sentiment", "biases")):
            spec_dr_pos = (
                adr_ctx.get("dealing_range_pos") or adr_ctx.get("dealing_range_position")
                if isinstance(adr_ctx, dict)
                else None
            )
            cot_ext = (
                "crowded_bullish"
                if cot_alignment_val == 1
                else ("crowded_bearish" if cot_alignment_val == -1 else ("none" if cot_alignment_val == 0 else None))
            )
            spec_summary = compute_specialist_consensus_summary(
                raw_spec, dealing_range_pos=spec_dr_pos, cot_extreme=cot_ext
            )
        else:
            spec_summary = raw_spec

        synergy = str(spec_summary.get("synergy_state", "")).strip()
        cons_mode = str(spec_summary.get("consensus", "")).strip()
        dom_bias = str(spec_summary.get("dominant_bias", "")).strip().lower()
        expected = "bullish" if test_direction == "buy" else "bearish"
        if dom_bias in ("", expected):
            synergy_labels = {
                "uncrowded_institutional_synergy": "Specialist Council: Uncrowded Institutional Synergy (Tech == Macro != Sentiment, +2)",
                "institutional_contrarian_synergy": "Specialist Council: Institutional Contrarian Synergy (Range Extreme Reversal, +2)",
                "institutional_alignment": "Specialist Council: Institutional Alignment (Unanimous & Uncrowded, +2)",
            }
            if synergy in synergy_labels:
                return 2, True, [synergy_labels[synergy]]
            if synergy == "crowded_unanimous_exhaustion" or (
                cons_mode == "unanimous_agreement"
                and synergy not in ("institutional_contrarian_synergy", "institutional_alignment")
            ):
                return 0, False, ["Specialist Council: crowded_unanimous_exhaustion (0 pts)"]
            if synergy == "crowded_tech_sent_trap_vs_macro":
                return 0, False, ["Specialist Council: crowded_tech_sent_trap_vs_macro (0 pts)"]
            if cons_mode in ("majority_agreement", "unanimous_institutional_reversal"):
                return 1, True, ["Specialist Council: Majority Agreement (+1)"]
    elif has_anchor and confluence_factors:
        lower_cf = [str(x).strip().lower() for x in confluence_factors]
        if any(
            f in lower_cf
            for f in ("uncrowded_institutional_synergy", "institutional_contrarian_synergy", "institutional_alignment")
        ):
            if any("contrarian" in cf for cf in lower_cf):
                return 2, False, ["Specialist Council: Institutional Contrarian Synergy (Range Extreme Reversal, +2)"]
            if any("institutional_alignment" in cf for cf in lower_cf):
                return 2, False, ["Specialist Council: Institutional Alignment (Unanimous & Uncrowded, +2)"]
            return 2, False, ["Specialist Council: Uncrowded Institutional Synergy (Tech == Macro != Sentiment, +2)"]
    return 0, False, []


def build_direction_confluence_scorer(
    *,
    sweep_result: Mapping[str, Any],
    quant_signals: Any,
    rsi_val: Any,
    as_of: Optional[datetime],
    h4_breaks: Any,
    d1_breaks: Any,
    atr_val: float,
    fvgs: Any,
    obs: Any,
    sr_zones: Any,
    recent_swings: Any,
    recent_h4_bars: Any,
    ema20_val: Any,
    ema50_val: Any,
    vix_row: Any,
    brief: Any,
    dxy_trend: Any,
    min_rr_ratio: float,
    intraday_min_sl_atr_mult: float,
    risk_cfg: Any,
    adr_ctx: Any,
    cot_alignment_val: Any,
    symbol: str,
    settings: Any,
    of_data: Any,
    pattern_row: Any,
    ws_eval_result: Any,
    specialist_biases: Any,
    confluence_factors: Any,
    is_prehoc: bool = False,
) -> Callable[[str, Any, Any, Any], tuple[int, list, list]]:
    """Return a bound per-direction confluence scorer closure."""

    def _compute_for_direction(test_direction, test_entry, test_sl, test_tp):
        test_direction = str(test_direction or "").strip().lower()
        score, anchor_q, best_dir_quant, best_opp_quant = _score_sweep_and_quant_anchor(
            sweep_result, quant_signals, test_direction
        )
        rsi_pts, rsi_ctx, anchor_r, rsi_issues = _score_rsi_and_session(rsi_val, test_direction, as_of)
        score = max(0, score + rsi_pts)
        rr_pts, rr_issues = _score_rr_and_adr(
            test_entry, test_sl, test_tp, atr_val, min_rr_ratio, intraday_min_sl_atr_mult, risk_cfg, adr_ctx
        )
        struct_pts, anchor_s, h4_al, h4_opp, d1_al = _score_h4_d1_structure(h4_breaks, d1_breaks, test_direction)
        zone_pts, anchor_z, near_fvg, near_ob, near_sr = _score_fvg_ob_sr(
            test_entry, atr_val, test_direction, fvgs, obs, sr_zones
        )
        ote_pts, in_ote = _score_ote_bonus(test_entry, test_direction, recent_swings, as_of)
        bm_pts, anchor_bm, bm_issues = _score_breakout_and_momentum(
            test_direction,
            test_entry,
            recent_h4_bars,
            ema20_val,
            ema50_val,
            rsi_val,
            h4_al,
            h4_opp,
            d1_al,
            (near_fvg, near_ob, near_sr, in_ote),
            confluence_factors,
            is_prehoc,
        )
        score += rr_pts + struct_pts + zone_pts + ote_pts + bm_pts

        macro_pts, macro_ctx, anchor_m, macro_issues = _score_macro_micro_and_pattern(
            vix_row, brief, symbol, test_direction, dxy_trend, cot_alignment_val, of_data, pattern_row
        )
        score = max(0, score + macro_pts)

        quant_zoo_anchor = False
        if quant_signals and best_dir_quant >= best_opp_quant:
            concordant_ids = {
                str(getattr(sig, "strategy_id", None) or getattr(sig, "strategy", None) or f"__sig_{idx}")
                for idx, sig in enumerate(quant_signals)
                if getattr(sig, "valid", True)
                and str(getattr(sig, "direction", "")).lower() == test_direction
                and max(float(getattr(sig, "edge_strength", 0.0) or 0.0), float(getattr(sig, "confidence", 0.0) or 0.0))
                >= 0.55
            }
            if len(concordant_ids) >= 2:
                score += 1
                quant_zoo_anchor = True

        ws_delta, anchor_ws, ws_factors = _score_workspace_alignment(ws_eval_result, test_direction)
        score = max(0, score + ws_delta)
        has_anchor = any(
            [anchor_q, anchor_r, anchor_s, anchor_z, in_ote, anchor_bm, anchor_m, quant_zoo_anchor, anchor_ws]
        )

        spec_pts, anchor_sp, spec_factors = _score_specialist_synergy(
            specialist_biases, settings, adr_ctx, cot_alignment_val, test_direction, confluence_factors, has_anchor
        )
        score += spec_pts
        if has_anchor or anchor_sp:
            score += rsi_ctx + macro_ctx

        issues = [*rsi_issues, *rr_issues, *bm_issues, *macro_issues]
        factors = [*ws_factors, *spec_factors]
        return min(max(score, 0), 20), issues, factors

    return _compute_for_direction
