"""Per-direction confluence scoring helper extracted from confluence_calculator."""

from datetime import datetime, timezone
import json
import logging
from collections.abc import Mapping
from typing import Any, Callable, Optional

import monika.core.primitives.clock as clock

logger = logging.getLogger("TradingAgent.ConfluenceCalculator")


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
        score = 0
        issues = []
        factors = []
        near_fvg = False
        near_ob = False
        near_sr = False
        in_ote = False
        has_directional_anchor = False
        context_bonus = 0
        test_direction = str(test_direction or "").strip().lower()
        test_dir = test_direction
        if (
            sweep_result.get("structure_confirmed")
            and str(sweep_result.get("valid_for_direction", "")).lower() == test_dir
        ):
            score += 2
            has_directional_anchor = True

        # Quant Alpha Strategy Edge Bonus (Directionally Separated)
        opp_dir = "sell" if test_dir == "buy" else "buy"
        best_dir_quant = 0.0
        best_opp_quant = 0.0
        if quant_signals:
            for s in quant_signals:
                if not getattr(s, "valid", False):
                    continue
                s_dir = str(getattr(s, "direction", "")).lower()
                s_conf = max(
                    float(getattr(s, "edge_strength", 0.0) or 0.0),
                    float(getattr(s, "confidence", 0.0) or 0.0),
                )
                if s_dir == test_dir and s_conf > best_dir_quant:
                    best_dir_quant = s_conf
                elif s_dir == opp_dir and s_conf > best_opp_quant:
                    best_opp_quant = s_conf
            if best_dir_quant >= 0.50 and best_dir_quant >= best_opp_quant:
                score += 2
                has_directional_anchor = True

        # === MECHANICAL VERIFICATION: RSI ===
        if rsi_val is not None:
            if 40 <= rsi_val <= 60:
                context_bonus += 1
            elif test_dir == "buy" and (rsi_val < 30 or 60 < rsi_val <= 68):
                score += 1  # Oversold bounce or bullish trend sweet spot
                has_directional_anchor = True
            elif test_dir == "sell" and (rsi_val > 70 or 32 <= rsi_val < 40):
                score += 1  # Overbought reversal or bearish trend sweet spot
                has_directional_anchor = True
            elif test_dir == "buy" and rsi_val > 70:
                issues.append(f"RSI overbought at {rsi_val:.1f} for BUY setup — invalidates rsi_neutral factor")
            elif test_dir == "sell" and rsi_val < 30:
                issues.append(f"RSI oversold at {rsi_val:.1f} for SELL setup — invalidates rsi_neutral factor")

        # === MECHANICAL VERIFICATION: Session Timing ===
        eval_time = as_of or clock.now()
        now_hour = eval_time.hour
        now_minute = eval_time.minute
        decimal_hour = now_hour + now_minute / 60

        is_london_prime = 8.0 <= decimal_hour < 11.0
        is_overlap = 13.0 <= decimal_hour < 16.0

        if is_overlap or is_london_prime:
            context_bonus += 1  # session_prime bonus (London Prime Open + London/NY Overlap)

        # Ensure score doesn't go below 0
        score = max(0, score)

        # RR
        if test_entry and test_sl and test_tp:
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
                    issues.append(
                        f"SL too tight: {sl_atr_ratio:.2f}x ATR (minimum {intraday_min_sl_atr_mult}x required)."
                    )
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
                    score += 1  # bonus: TP well-positioned within the ADR target band
                if sl_dist > sl_adr_max * 1.1:
                    sl_pct_lbl = float(risk_cfg.get("intraday_max_sl_adr_pct", 0.75)) * 100.0
                    issues.append(
                        f"SL exceeds intraday-range max ({sl_dist:.5f} > {sl_adr_max:.5f}, {sl_pct_lbl:.0f}% ADR)."
                    )

        # H4 & D1 Structure Alignment (H4 takes priority over lagging D1)
        h4_dir = (
            str(
                (h4_breaks.get("direction") if isinstance(h4_breaks, dict) else getattr(h4_breaks, "direction", ""))
                or ""
            ).lower()
            if h4_breaks
            else ""
        )
        d1_dir = (
            str(
                (d1_breaks.get("direction") if isinstance(d1_breaks, dict) else getattr(d1_breaks, "direction", ""))
                or ""
            ).lower()
            if d1_breaks
            else ""
        )
        h4_aligned = (test_direction == "buy" and h4_dir == "bullish") or (
            test_direction == "sell" and h4_dir == "bearish"
        )
        h4_opposed = (test_direction == "buy" and h4_dir == "bearish") or (
            test_direction == "sell" and h4_dir == "bullish"
        )
        d1_aligned = (test_direction == "buy" and d1_dir == "bullish") or (
            test_direction == "sell" and d1_dir == "bearish"
        )
        if h4_aligned:
            score += 2
            has_directional_anchor = True
        if d1_aligned and not h4_opposed:
            score += 1 if h4_aligned else 2
            has_directional_anchor = True

        # FVG/OB Proximity (Directionally Aligned)
        if test_entry and atr_val > 0:
            proximity = atr_val * 0.5
            near_fvg = False
            for fvg in fvgs:
                fvg_dir = str(
                    getattr(fvg, "direction", "")
                    or (fvg.get("direction") if isinstance(fvg, dict) else "")
                    or (fvg.get("type") if isinstance(fvg, dict) else "")
                ).lower()
                is_fvg_aligned = (test_direction == "buy" and "bull" in fvg_dir) or (
                    test_direction == "sell" and "bear" in fvg_dir
                )
                if not is_fvg_aligned:
                    continue
                g_low = float(
                    getattr(fvg, "gap_low", 0.0)
                    or (fvg.get("gap_low", 0.0) if isinstance(fvg, dict) else 0.0)
                    or (fvg.get("price_low", 0.0) if isinstance(fvg, dict) else 0.0)
                )
                g_high = float(
                    getattr(fvg, "gap_high", 0.0)
                    or (fvg.get("gap_high", 0.0) if isinstance(fvg, dict) else 0.0)
                    or (fvg.get("price_high", 0.0) if isinstance(fvg, dict) else 0.0)
                )
                if test_direction == "buy" and g_low - proximity <= test_entry <= g_high + proximity:
                    near_fvg = True
                    break
                if test_direction == "sell" and g_low - proximity <= test_entry <= g_high + proximity:
                    near_fvg = True
                    break
            if near_fvg:
                score += 2
                has_directional_anchor = True

            near_ob = False
            for ob in obs:
                ob_dir = str(
                    getattr(ob, "direction", "")
                    or (ob.get("direction") if isinstance(ob, dict) else "")
                    or (ob.get("type") if isinstance(ob, dict) else "")
                ).lower()
                is_ob_aligned = (test_direction == "buy" and "bull" in ob_dir) or (
                    test_direction == "sell" and "bear" in ob_dir
                )
                if not is_ob_aligned:
                    continue
                p_low = float(
                    getattr(ob, "price_low", 0.0) or (ob.get("price_low", 0.0) if isinstance(ob, dict) else 0.0)
                )
                p_high = float(
                    getattr(ob, "price_high", 0.0) or (ob.get("price_high", 0.0) if isinstance(ob, dict) else 0.0)
                )
                if p_low - proximity <= test_entry <= p_high + proximity:
                    near_ob = True
                    break
            if near_ob:
                score += 2
                has_directional_anchor = True

            if not near_fvg and not near_ob:
                logger.debug(f"Entry {test_entry} not near any aligned H4 FVG or Order Block (optional confluence).")

        # S/R Zone Bonus
        if test_entry and atr_val > 0:
            near_sr = False
            for sr in sr_zones:
                sr_low = float(
                    getattr(sr, "price_low", 0.0) or (sr.get("price_low", 0.0) if isinstance(sr, dict) else 0.0)
                )
                sr_high = float(
                    getattr(sr, "price_high", 0.0) or (sr.get("price_high", 0.0) if isinstance(sr, dict) else 0.0)
                )
                if sr_low > 0 and sr_high > 0 and sr_low - atr_val * 0.25 <= test_entry <= sr_high + atr_val * 0.25:
                    near_sr = True
                    break
            if near_sr:
                score += 1
                has_directional_anchor = True

        # OTE Bonus
        if test_entry and len(recent_swings) >= 2:
            s1 = recent_swings[0]
            s2 = recent_swings[1]
            s1_type = s1.get("type") if isinstance(s1, dict) else getattr(s1, "type", None)
            s2_type = s2.get("type") if isinstance(s2, dict) else getattr(s2, "type", None)
            if s1_type is not None and s2_type is not None and s1_type != s2_type:
                now_utc = as_of or clock.now()
                if now_utc.tzinfo is None:
                    now_utc = now_utc.replace(tzinfo=timezone.utc)
                s1_ts_raw = s1.get("timestamp") if isinstance(s1, dict) else getattr(s1, "timestamp", None)
                s2_ts_raw = s2.get("timestamp") if isinstance(s2, dict) else getattr(s2, "timestamp", None)
                if isinstance(s1_ts_raw, datetime) and isinstance(s2_ts_raw, datetime):
                    s1_ts = s1_ts_raw.replace(tzinfo=timezone.utc) if s1_ts_raw.tzinfo is None else s1_ts_raw
                    s2_ts = s2_ts_raw.replace(tzinfo=timezone.utc) if s2_ts_raw.tzinfo is None else s2_ts_raw
                    if (now_utc - s1_ts).days <= 14 and (now_utc - s2_ts).days <= 14:
                        p1 = float(s1.get("price", 0.0) if isinstance(s1, dict) else getattr(s1, "price", 0.0))
                        p2 = float(s2.get("price", 0.0) if isinstance(s2, dict) else getattr(s2, "price", 0.0))
                        high = max(p1, p2)
                        low = min(p1, p2)
                        swing_range = high - low
                        if swing_range > 0:
                            if test_direction == "buy":
                                fib = (high - test_entry) / swing_range
                            else:
                                fib = (test_entry - low) / swing_range
                            if 0.618 <= fib <= 0.786:
                                score += 1
                                in_ote = True
                                has_directional_anchor = True

        # === MECHANICAL VERIFICATION: Regime B Breakout / Momentum Expansion ===
        breakout_ok = False
        volume_ok = False
        trend_ok = False
        momentum_ok = False

        if recent_h4_bars and len(recent_h4_bars) >= 5 and test_entry:
            prior_bars = recent_h4_bars[1:]
            prior_highs = [float(b["high"]) for b in prior_bars]
            prior_lows = [float(b["low"]) for b in prior_bars]
            allow_d1_break_fallback = bool(confluence_factors) and not h4_opposed
            if test_dir == "buy" and (
                test_entry >= max(prior_highs) or h4_aligned or (allow_d1_break_fallback and d1_aligned)
            ):
                breakout_ok = True
            elif test_dir == "sell" and (
                test_entry <= min(prior_lows) or h4_aligned or (allow_d1_break_fallback and d1_aligned)
            ):
                breakout_ok = True

            vols = [float(b.get("volume", 0.0) or 0.0) for b in recent_h4_bars]
            prior_vols = vols[1:]
            mean_prior_vol = sum(prior_vols) / len(prior_vols) if prior_vols else 0.0
            recent_vol = vols[0]
            if mean_prior_vol > 0 and (recent_vol / mean_prior_vol) >= 1.15:
                volume_ok = True

        if ema20_val is not None and ema50_val is not None:
            if test_dir == "buy" and (
                ema20_val >= ema50_val or (test_entry and test_entry >= max(ema20_val, ema50_val))
            ):
                trend_ok = True
            elif test_dir == "sell" and (
                ema20_val <= ema50_val or (test_entry and test_entry <= min(ema20_val, ema50_val))
            ):
                trend_ok = True
        elif h4_aligned or (d1_aligned and not h4_opposed):
            trend_ok = True

        if rsi_val is not None:
            if test_dir == "buy" and rsi_val >= 55.0:
                momentum_ok = True
            elif test_dir == "sell" and rsi_val <= 45.0:
                momentum_ok = True

        zone_anchored = bool(near_fvg or near_ob or near_sr or in_ote)
        dir_volume_ok = volume_ok and (breakout_ok or trend_ok or momentum_ok)
        if confluence_factors:
            if "breakout_expansion" in confluence_factors:
                if breakout_ok:
                    score += 2
                    has_directional_anchor = True
                elif not zone_anchored:
                    issues.append(
                        f"breakout_expansion factor claimed but entry {test_entry} does not breach recent 20-period swing high/low"
                    )
            if "volume_expansion" in confluence_factors:
                if dir_volume_ok:
                    score += 2
                    has_directional_anchor = True
                elif not zone_anchored:
                    issues.append(
                        "volume_expansion factor claimed without directional confirmation or RVOL >= 1.15x average volume"
                    )
            if "trend_continuation" in confluence_factors:
                if trend_ok:
                    score += 2
                    has_directional_anchor = True
                elif not zone_anchored:
                    issues.append("trend_continuation factor claimed but EMA/D1 structure does not confirm trend")
            if "momentum_expansion" in confluence_factors:
                if momentum_ok:
                    score += 1
                    has_directional_anchor = True
                elif not zone_anchored:
                    issues.append(
                        f"momentum_expansion factor claimed but RSI={rsi_val} does not indicate momentum expansion"
                    )
        else:
            zone_pts = (2 if near_fvg else 0) + (2 if near_ob else 0) + (1 if near_sr else 0) + (1 if in_ote else 0)
            breakout_pts = (
                (2 if breakout_ok else 0)
                + (2 if dir_volume_ok else 0)
                + (2 if trend_ok else 0)
                + (1 if momentum_ok else 0)
            )
            if is_prehoc:
                combined_zone_trend = min(6, zone_pts + (2 if trend_ok else 0) + (1 if momentum_ok else 0))
                target_pts = max(breakout_pts, combined_zone_trend)
            else:
                target_pts = breakout_pts
            if target_pts > zone_pts:
                score += target_pts - zone_pts
                has_directional_anchor = True

        # VIX
        if vix_row:
            vix_close = float(vix_row["close"])
            if vix_close < 20:
                context_bonus += 1
            elif vix_close >= 30:
                issues.append(f"VIX={vix_close:.1f} >= 30 (system-level pause threshold).")

        # Fundamental Bias
        brief_json = (
            brief.get("structured_json") if isinstance(brief, dict) else getattr(brief, "structured_json", None)
        )
        if brief and brief_json:
            try:
                b_data = json.loads(brief_json)
                import re as _re

                clean_sym = _re.sub(r"[^A-Z]", "", symbol.upper())
                matrix = b_data.get("per_asset_macro_matrix", {})
                asset_entry = matrix.get(clean_sym) or matrix.get(symbol.upper())

                asset_bias = ""
                if isinstance(asset_entry, dict):
                    asset_bias = str(asset_entry.get("directional_bias", "")).lower()

                if asset_bias:
                    if test_direction == "buy":
                        if "bullish" in asset_bias:
                            score += 2
                            has_directional_anchor = True
                            if "strong" in asset_bias:
                                score += 1
                    else:
                        if "bearish" in asset_bias:
                            score += 2
                            has_directional_anchor = True
                            if "strong" in asset_bias:
                                score += 1
                else:
                    c_bias = b_data.get("currency_bias", {})
                    base = clean_sym[:3]
                    quote = clean_sym[3:6]
                    base_bias = str(c_bias.get(base, "")).lower()
                    if not base_bias and base in ("XTI", "XBR"):
                        base_bias = str(c_bias.get("OIL", "")).lower()
                    elif not base_bias and base == "XAU":
                        base_bias = str(c_bias.get("GOLD", "")).lower()

                    quote_bias = str(c_bias.get(quote, "")).lower()
                    if not quote_bias and quote == "USD":
                        quote_bias = str(c_bias.get("USD", "")).lower()

                    # Net directional differential scoring:
                    # Avoid dual-award when base and quote have the same bias direction
                    b_score = (
                        2
                        if "strong_bull" in base_bias
                        else (
                            1
                            if "bull" in base_bias
                            else (-2 if "strong_bear" in base_bias else (-1 if "bear" in base_bias else 0))
                        )
                    )
                    q_score = (
                        2
                        if "strong_bull" in quote_bias
                        else (
                            1
                            if "bull" in quote_bias
                            else (-2 if "strong_bear" in quote_bias else (-1 if "bear" in quote_bias else 0))
                        )
                    )
                    net_diff = b_score - q_score

                    if test_direction == "buy":
                        if net_diff >= 2:
                            score += 3
                            has_directional_anchor = True
                        elif net_diff >= 1:
                            score += 2
                            has_directional_anchor = True
                    else:
                        if net_diff <= -2:
                            score += 3
                            has_directional_anchor = True
                        elif net_diff <= -1:
                            score += 2
                            has_directional_anchor = True
            except Exception as exc:
                logger.debug("ConfluenceScorer brief currency bias parsing skipped: %s", exc)

        # DXY confirms
        is_usd_base = symbol.startswith("USD")
        is_usd_quote = symbol.endswith("USD")
        if dxy_trend == "strengthening":
            if (test_direction == "buy" and is_usd_base) or (test_direction == "sell" and is_usd_quote):
                score += 1
                has_directional_anchor = True
        elif dxy_trend == "weakening":
            if (test_direction == "buy" and is_usd_quote) or (test_direction == "sell" and is_usd_base):
                score += 1
                has_directional_anchor = True

        # cot_aligned scoring (uniformly require favorable alignment across both pre-hoc and directional calls)
        if cot_alignment_val is not None:
            is_favor = (test_direction == "buy" and cot_alignment_val == -1) or (
                test_direction == "sell" and cot_alignment_val == 1
            )
            if is_favor:
                score += 1
                has_directional_anchor = True

        # F11: Microstructure confirmation
        if of_data:
            vpin_val = of_data.get("vpin")
            if vpin_val is not None:
                if vpin_val < 0.50:
                    context_bonus += 1
                elif vpin_val > 0.70:
                    score = max(0, score - 1)
                    issues.append(f"Toxic informed flow (VPIN={vpin_val:.2f} > 0.70)")
            else:
                bias = str(of_data.get("bias", "")).lower()
                if (test_direction == "buy" and "bull" in bias) or (test_direction == "sell" and "bear" in bias):
                    score += 1
                    has_directional_anchor = True

        # Historical Chart Pattern Similarity Alignment (+1 point)
        if pattern_row and pattern_row.get("confidence", "") in ("high", "medium"):
            p_bias = pattern_row.get("overall_bias", "neutral")
            if (test_direction == "buy" and p_bias == "bullish") or (test_direction == "sell" and p_bias == "bearish"):
                score += 1
                has_directional_anchor = True

        # Quantitative Factor Zoo Consensus (+1 point ONLY when >= 2 distinct valid strategies agree)
        if quant_signals and best_dir_quant >= best_opp_quant:
            concordant_ids = {
                str(getattr(sig, "strategy_id", None) or getattr(sig, "strategy", None) or f"__sig_{idx}")
                for idx, sig in enumerate(quant_signals)
                if getattr(sig, "valid", True)
                and str(getattr(sig, "direction", "")).lower() == test_direction.lower()
                and max(float(getattr(sig, "edge_strength", 0.0) or 0.0), float(getattr(sig, "confidence", 0.0) or 0.0))
                >= 0.55
            }
            if len(concordant_ids) >= 2:
                score += 1
                has_directional_anchor = True

        # 7. User Chart Workspace Indicator Alignment (±2 pts max)
        if ws_eval_result:
            try:
                overall = ws_eval_result.get("overall", {})
                ws_bias = str(overall.get("bias", "NEUTRAL")).upper()
                bull_cnt = int(overall.get("bullish_count", 0))
                bear_cnt = int(overall.get("bearish_count", 0))
                total_dir = bull_cnt + bear_cnt
                align_pct = float(overall.get("alignment_pct", 0.0))

                dir_test = str(test_direction or "").strip().upper()
                if total_dir >= 2 and ws_bias in ("BULLISH", "BEARISH"):
                    expected_bias = "BULLISH" if dir_test == "BUY" else "BEARISH"
                    if ws_bias == expected_bias:
                        if total_dir >= 3 and align_pct >= 75.0:
                            score += 2
                            has_directional_anchor = True
                            factors.append(f"User Chart Workspace Strong Alignment ({ws_bias} {align_pct:.0f}%)")
                        elif align_pct >= 60.0:
                            score += 1
                            has_directional_anchor = True
                            factors.append(f"User Chart Workspace Alignment ({ws_bias} {align_pct:.0f}%)")
                    else:
                        if total_dir >= 3 and align_pct >= 75.0:
                            score = max(0, score - 1)
                            factors.append(
                                f"User Chart Workspace Divergence ({ws_bias} {align_pct:.0f}% opposes {dir_test})"
                            )
            except Exception as e:
                logger.debug(f"Workspace alignment evaluation error: {e}")

        # 8. Specialist Council Synergy & Alignment (+2 pts for uncrowded_institutional_synergy / unanimous)
        raw_spec = specialist_biases or (settings.get("specialist_biases") if isinstance(settings, dict) else None)
        if isinstance(raw_spec, dict) and raw_spec:
            from monika.application.analysis.stages.per_asset.specialist_council import (
                compute_specialist_consensus_summary,
            )

            if any(k in raw_spec for k in ("technical", "macro", "sentiment", "biases")):
                spec_dr_pos = (
                    adr_ctx.get("dealing_range_pos") or adr_ctx.get("dealing_range_position")
                    if isinstance(adr_ctx, dict)
                    else None
                )
                cot_ext_arg = (
                    "crowded_bullish"
                    if cot_alignment_val == 1
                    else (
                        "crowded_bearish" if cot_alignment_val == -1 else ("none" if cot_alignment_val == 0 else None)
                    )
                )
                spec_summary = compute_specialist_consensus_summary(
                    raw_spec,
                    dealing_range_pos=spec_dr_pos,
                    cot_extreme=cot_ext_arg,
                )
            else:
                spec_summary = raw_spec

            synergy_state = str(spec_summary.get("synergy_state", "")).strip()
            consensus_mode = str(spec_summary.get("consensus", "")).strip()
            dom_bias = str(spec_summary.get("dominant_bias", "")).strip().lower()
            expected_spec_bias = "bullish" if test_direction == "buy" else "bearish"

            if dom_bias in ("", expected_spec_bias):
                if synergy_state == "uncrowded_institutional_synergy":
                    score += 2
                    has_directional_anchor = True
                    factors.append(
                        "Specialist Council: Uncrowded Institutional Synergy (Tech == Macro != Sentiment, +2)"
                    )
                elif synergy_state == "institutional_contrarian_synergy":
                    score += 2
                    has_directional_anchor = True
                    factors.append("Specialist Council: Institutional Contrarian Synergy (Range Extreme Reversal, +2)")
                elif synergy_state == "institutional_alignment":
                    score += 2
                    has_directional_anchor = True
                    factors.append("Specialist Council: Institutional Alignment (Unanimous & Uncrowded, +2)")
                elif synergy_state == "crowded_unanimous_exhaustion" or (
                    consensus_mode == "unanimous_agreement"
                    and synergy_state not in ("institutional_contrarian_synergy", "institutional_alignment")
                ):
                    factors.append("Specialist Council: crowded_unanimous_exhaustion (0 pts)")
                elif synergy_state == "crowded_tech_sent_trap_vs_macro":
                    factors.append("Specialist Council: crowded_tech_sent_trap_vs_macro (0 pts)")
                elif consensus_mode in ("majority_agreement", "unanimous_institutional_reversal"):
                    score += 1
                    has_directional_anchor = True
                    factors.append("Specialist Council: Majority Agreement (+1)")
        elif (
            has_directional_anchor
            and confluence_factors
            and any(
                f in [str(x).strip().lower() for x in confluence_factors]
                for f in (
                    "uncrowded_institutional_synergy",
                    "institutional_contrarian_synergy",
                    "institutional_alignment",
                )
            )
        ):
            score += 2
            if any("contrarian" in str(x).lower() for x in confluence_factors):
                factors.append("Specialist Council: Institutional Contrarian Synergy (Range Extreme Reversal, +2)")
            elif any("institutional_alignment" in str(x).lower() for x in confluence_factors):
                factors.append("Specialist Council: Institutional Alignment (Unanimous & Uncrowded, +2)")
            else:
                factors.append("Specialist Council: Uncrowded Institutional Synergy (Tech == Macro != Sentiment, +2)")

        if has_directional_anchor:
            score += context_bonus

        score = min(max(score, 0), 20)
        return score, issues, factors

    return _compute_for_direction
