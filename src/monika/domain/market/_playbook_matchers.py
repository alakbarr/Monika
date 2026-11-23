"""
Deterministic Archetype Matchers for PlaybookScreener (Archetypes 1-13).
"""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any, Callable, Dict, List, Optional, Tuple

from monika.domain.market._playbook_models import PlaybookSpec, PlaybookTriggerSignal


@dataclass
class PlaybookEvalContext:
    """Precomputed bar series, indicators, and session metrics for playbook evaluation."""

    bars: List[Dict[str, Any]]
    closes: List[float]
    highs: List[float]
    lows: List[float]
    opens: List[float]
    volumes: List[float]
    current_close: float
    current_open: float
    current_high: float
    current_low: float
    current_vol: float
    atr: float
    rsi: float
    ema9: float
    ema20: float
    ema21: float
    ema34: float
    ema40: float
    ema50: float
    ema200: float
    avg_vol20: float
    hour_utc: int
    pre_london_high: float
    pre_london_low: float
    donchian_high20: float
    donchian_low20: float
    std20: float
    stoch14_k: float
    stoch14_d: float
    upper_wick: float
    lower_wick: float
    candle_body: float
    swing_high12: float
    swing_low12: float
    prec: int
    macro_regime: Optional[str]
    get_donchian: Callable[[int], Tuple[float, float]]
    compute_ema: Callable[[List[float], int], float]
    compute_stoch: Callable[[List[float], List[float], List[float], int, int], Tuple[float, float]]
    create_signal: Callable[
        [PlaybookSpec, str, float, float, int, List[str], Optional[str]],
        Optional[PlaybookTriggerSignal],
    ]


def match_session_and_breakout_archetypes(
    spec: PlaybookSpec,
    name_lower: str,
    ctx: PlaybookEvalContext,
    monitoring_playbooks: List[Dict[str, str]],
) -> Tuple[bool, Optional[PlaybookTriggerSignal]]:
    """Evaluate Archetypes 1-6 (Session breakouts, fades, reversals, and Donchian channels)."""
    prec = ctx.prec
    atr = ctx.atr
    current_close = ctx.current_close
    current_open = ctx.current_open
    current_high = ctx.current_high
    current_low = ctx.current_low
    current_vol = ctx.current_vol
    hour_utc = ctx.hour_utc
    pre_london_high = ctx.pre_london_high
    pre_london_low = ctx.pre_london_low
    macro_regime = ctx.macro_regime

    # Archetype 1: London Open Volume Expansion Breakout
    if "london_expansion" in name_lower:
        signal: Optional[PlaybookTriggerSignal] = None
        if hour_utc in (7, 8, 9):
            vol_ok = current_vol >= 1.05 * ctx.avg_vol20
            if current_close > pre_london_high and current_close > current_open and vol_ok:
                signal = ctx.create_signal(
                    spec,
                    "BUY",
                    current_close,
                    atr,
                    prec,
                    [
                        f"Hour {hour_utc}:00 UTC aligns with European liquidity expansion window (07:00-09:00 UTC)",
                        f"H1 Close ({current_close:.{prec}f}) broke strictly above pre-London high ({pre_london_high:.{prec}f})",
                        f"Tick volume ({current_vol:.0f}) confirms volume expansion (>= 1.05x 20-MA {ctx.avg_vol20:.0f})",
                    ],
                    macro_regime,
                )
            elif current_close < pre_london_low and current_close < current_open and vol_ok:
                signal = ctx.create_signal(
                    spec,
                    "SELL",
                    current_close,
                    atr,
                    prec,
                    [
                        f"Hour {hour_utc}:00 UTC aligns with European liquidity expansion window (07:00-09:00 UTC)",
                        f"H1 Close ({current_close:.{prec}f}) broke strictly below pre-London low ({pre_london_low:.{prec}f})",
                        f"Tick volume ({current_vol:.0f}) confirms volume expansion (>= 1.05x 20-MA {ctx.avg_vol20:.0f})",
                    ],
                    macro_regime,
                )
        else:
            monitoring_playbooks.append(
                {
                    "name": spec.name,
                    "status": f"Inactive outside London open window (Current: {hour_utc:02d}:00 UTC)",
                }
            )
        return True, signal

    # Archetype 2: Asian Range Breakout
    if "asian_range_breakout" in name_lower:
        signal = None
        if hour_utc in (7, 8):
            if current_close > pre_london_high and current_close > ctx.ema50:
                signal = ctx.create_signal(
                    spec,
                    "BUY",
                    current_close,
                    atr,
                    prec,
                    [
                        f"Hour {hour_utc}:00 UTC Asian session breakout",
                        f"H1 Close ({current_close:.{prec}f}) broke above Asian range ({pre_london_high:.{prec}f})",
                        f"Trend alignment: Close > EMA50 ({ctx.ema50:.{prec}f})",
                    ],
                    macro_regime,
                )
            elif current_close < pre_london_low and current_close < ctx.ema50:
                signal = ctx.create_signal(
                    spec,
                    "SELL",
                    current_close,
                    atr,
                    prec,
                    [
                        f"Hour {hour_utc}:00 UTC Asian session breakdown",
                        f"H1 Close ({current_close:.{prec}f}) broke below Asian range ({pre_london_low:.{prec}f})",
                        f"Trend alignment: Close < EMA50 ({ctx.ema50:.{prec}f})",
                    ],
                    macro_regime,
                )
        return True, signal

    # Archetype 3: Tokyo / Asian Range Fade & Drift (Mean Reversion)
    if (
        "tokyo_range_fade" in name_lower
        or "asian_range_fade" in name_lower
        or "tokyo_w" in name_lower
        or "asian_lunch_drift" in name_lower
    ):
        signal = None
        if hour_utc in (1, 2, 3, 4, 5, 6):
            near_high = current_high >= pre_london_high - (0.2 * atr)
            near_low = current_low <= pre_london_low + (0.2 * atr)
            if near_high and current_close < current_open and ctx.rsi > 58:
                signal = ctx.create_signal(
                    spec,
                    "SELL",
                    current_close,
                    atr,
                    prec,
                    [
                        f"Tokyo/Asian Session ({hour_utc:02d}:00 UTC) range fade setup",
                        f"Tested upper boundary ({pre_london_high:.{prec}f}) with bearish rejection candle",
                        f"RSI exhausted ({ctx.rsi:.1f} > 58)",
                    ],
                    macro_regime,
                )
            elif near_low and current_close > current_open and ctx.rsi < 42:
                signal = ctx.create_signal(
                    spec,
                    "BUY",
                    current_close,
                    atr,
                    prec,
                    [
                        f"Tokyo/Asian Session ({hour_utc:02d}:00 UTC) range fade setup",
                        f"Tested lower boundary ({pre_london_low:.{prec}f}) with bullish rejection candle",
                        f"RSI oversold ({ctx.rsi:.1f} < 42)",
                    ],
                    macro_regime,
                )
        return True, signal

    # Archetype 4: New York Reversal / Morning Thrust
    if "ny_reversal" in name_lower:
        signal = None
        if hour_utc in (13, 14, 15, 16):
            prior_high = max(ctx.highs[-5:-1]) if len(ctx.highs) >= 5 else current_high
            prior_low = min(ctx.lows[-5:-1]) if len(ctx.lows) >= 5 else current_low
            if (
                current_high >= prior_high
                and current_close < current_open
                and (current_high - current_close) > (current_close - current_low)
            ):
                signal = ctx.create_signal(
                    spec,
                    "SELL",
                    current_close,
                    atr,
                    prec,
                    [
                        f"NY Session ({hour_utc:02d}:00 UTC) liquidity grab & reversal",
                        f"Swept liquidity above {prior_high:.{prec}f} with strong bearish rejection wick",
                    ],
                    macro_regime,
                )
            elif (
                current_low <= prior_low
                and current_close > current_open
                and (current_close - current_low) > (current_high - current_close)
            ):
                signal = ctx.create_signal(
                    spec,
                    "BUY",
                    current_close,
                    atr,
                    prec,
                    [
                        f"NY Session ({hour_utc:02d}:00 UTC) liquidity grab & reversal",
                        f"Swept liquidity below {prior_low:.{prec}f} with strong bullish rejection wick",
                    ],
                    macro_regime,
                )
        return True, signal

    # Archetype 5: London Fix Reversal
    if "london_fix_reversal" in name_lower:
        signal = None
        if hour_utc in (15, 16, 17):
            if ctx.rsi > 65 and current_close < current_open:
                signal = ctx.create_signal(
                    spec,
                    "SELL",
                    current_close,
                    atr,
                    prec,
                    [
                        f"London Fix ({hour_utc:02d}:00 UTC) rebalancing exhaustion",
                        f"RSI stretched ({ctx.rsi:.1f} > 65) with bearish closing momentum",
                    ],
                    macro_regime,
                )
            elif ctx.rsi < 35 and current_close > current_open:
                signal = ctx.create_signal(
                    spec,
                    "BUY",
                    current_close,
                    atr,
                    prec,
                    [
                        f"London Fix ({hour_utc:02d}:00 UTC) rebalancing exhaustion",
                        f"RSI oversold ({ctx.rsi:.1f} < 35) with bullish closing momentum",
                    ],
                    macro_regime,
                )
        return True, signal

    # Archetype 6: Donchian Channel Breakouts (Dynamic N-Period)
    if "donchian" in name_lower or "dch_" in name_lower:
        signal = None
        m_dch = re.search(r"(?:dch|donchian)_(\d+)", name_lower)
        dch_period = int(m_dch.group(1)) if m_dch else 20
        dch_h, dch_l = ctx.get_donchian(dch_period)
        if current_close > dch_h and current_close > current_open:
            signal = ctx.create_signal(
                spec,
                "BUY",
                current_close,
                atr,
                prec,
                [
                    f"{dch_period}-bar Donchian High Breakout ({dch_h:.{prec}f})",
                    f"Impulse close ({current_close:.{prec}f}) above {dch_period}-period highest high",
                ],
                macro_regime,
            )
        elif current_close < dch_l and current_close < current_open:
            signal = ctx.create_signal(
                spec,
                "SELL",
                current_close,
                atr,
                prec,
                [
                    f"{dch_period}-bar Donchian Low Breakdown ({dch_l:.{prec}f})",
                    f"Impulse close ({current_close:.{prec}f}) below {dch_period}-period lowest low",
                ],
                macro_regime,
            )
        return True, signal

    return False, None


def match_technical_archetypes(
    spec: PlaybookSpec,
    name_lower: str,
    ctx: PlaybookEvalContext,
) -> Tuple[bool, Optional[PlaybookTriggerSignal]]:
    """Evaluate Archetypes 7-13 (EMA bounce, Bollinger, Stochastic, Pinbar, Consecutive, FVG, ADR)."""
    prec = ctx.prec
    atr = ctx.atr
    current_close = ctx.current_close
    current_open = ctx.current_open
    current_high = ctx.current_high
    current_low = ctx.current_low
    macro_regime = ctx.macro_regime

    # Archetype 7: EMA Bounces & Trend Retests (Dynamic Period P: 9, 20, 21, 34, 40, 50, 200)
    if "ema" in name_lower and (
        "bounce" in name_lower
        or "retest" in name_lower
        or "touch" in name_lower
        or "cross" in name_lower
        or "ribbon" in name_lower
        or "pullback" in name_lower
    ):
        signal: Optional[PlaybookTriggerSignal] = None
        m_ema = re.search(r"ema(\d+)", name_lower)
        ema_p_num = int(m_ema.group(1)) if m_ema else 21
        ema_map = {
            9: ctx.ema9,
            20: ctx.ema20,
            21: ctx.ema21,
            34: ctx.ema34,
            40: ctx.ema40,
            50: ctx.ema50,
            200: ctx.ema200,
        }
        ema_target = ema_map.get(ema_p_num)
        if ema_target is None:
            ema_target = ctx.compute_ema(ctx.closes, ema_p_num)

        bullish_context = (ctx.ema9 > ctx.ema21) or (current_close > ctx.ema50)
        bearish_context = (ctx.ema9 < ctx.ema21) or (current_close < ctx.ema50)

        if bullish_context and current_low <= ema_target + (0.25 * atr) and current_close >= ema_target:
            signal = ctx.create_signal(
                spec,
                "BUY",
                current_close,
                atr,
                prec,
                [
                    f"EMA{ema_p_num} ({ema_target:.{prec}f}) dynamic trend support bounce",
                    f"Price held EMA{ema_p_num} buffer and closed bullish ({current_close:.{prec}f})",
                ],
                macro_regime,
            )
        elif bearish_context and current_high >= ema_target - (0.25 * atr) and current_close <= ema_target:
            signal = ctx.create_signal(
                spec,
                "SELL",
                current_close,
                atr,
                prec,
                [
                    f"EMA{ema_p_num} ({ema_target:.{prec}f}) dynamic trend resistance rejection",
                    f"Price rejected EMA{ema_p_num} buffer and closed bearish ({current_close:.{prec}f})",
                ],
                macro_regime,
            )
        return True, signal

    # Archetype 8: Bollinger Band & Standard Deviation Fades
    if "bollinger" in name_lower or "bb" in name_lower or "dev" in name_lower:
        signal = None
        m_bb = re.search(r"(?:bb_?|dev)(\d+)", name_lower)
        if m_bb:
            raw_dev = int(m_bb.group(1))
            bb_mult = raw_dev / 10.0 if raw_dev >= 10 else float(raw_dev)
        else:
            bb_mult = 2.0

        upper_bb = ctx.ema21 + (bb_mult * ctx.std20)
        lower_bb = ctx.ema21 - (bb_mult * ctx.std20)

        if current_high >= upper_bb and current_close < upper_bb and current_close < current_open:
            signal = ctx.create_signal(
                spec,
                "SELL",
                current_close,
                atr,
                prec,
                [
                    f"Price pierced {bb_mult:.1f}-std Upper Band ({upper_bb:.{prec}f})",
                    "Bearish mean-reversion candle closed back inside bands",
                ],
                macro_regime,
            )
        elif current_low <= lower_bb and current_close > lower_bb and current_close > current_open:
            signal = ctx.create_signal(
                spec,
                "BUY",
                current_close,
                atr,
                prec,
                [
                    f"Price pierced {bb_mult:.1f}-std Lower Band ({lower_bb:.{prec}f})",
                    "Bullish mean-reversion candle closed back inside bands",
                ],
                macro_regime,
            )
        return True, signal

    # Archetype 9: Stochastic Oscillator Crosses & Pullbacks
    if "stoch" in name_lower:
        signal = None
        m_st = re.search(r"stoch(\d+)", name_lower)
        k_per = int(m_st.group(1)) if m_st else 14
        k_val, d_val = (
            (ctx.stoch14_k, ctx.stoch14_d)
            if k_per == 14
            else ctx.compute_stoch(ctx.closes, ctx.highs, ctx.lows, k_per, 3)
        )

        if k_val < 35 and k_val > d_val and current_close > current_open:
            signal = ctx.create_signal(
                spec,
                "BUY",
                current_close,
                atr,
                prec,
                [
                    f"Stochastic({k_per}) oversold bullish cross (%K={k_val:.1f} > %D={d_val:.1f})",
                    "Bullish close confirming upward momentum",
                ],
                macro_regime,
            )
        elif k_val > 65 and k_val < d_val and current_close < current_open:
            signal = ctx.create_signal(
                spec,
                "SELL",
                current_close,
                atr,
                prec,
                [
                    f"Stochastic({k_per}) overbought bearish cross (%K={k_val:.1f} < %D={d_val:.1f})",
                    "Bearish close confirming downward momentum",
                ],
                macro_regime,
            )
        elif "trend" in name_lower or "confluence" in name_lower:
            if current_close > ctx.ema50 and k_val > d_val and k_val < 65 and current_close > current_open:
                signal = ctx.create_signal(
                    spec,
                    "BUY",
                    current_close,
                    atr,
                    prec,
                    [
                        f"Stochastic({k_per}) trend-pullback cross aligned > EMA50",
                        f"K={k_val:.1f} crossed above D={d_val:.1f}",
                    ],
                    macro_regime,
                )
            elif current_close < ctx.ema50 and k_val < d_val and k_val > 35 and current_close < current_open:
                signal = ctx.create_signal(
                    spec,
                    "SELL",
                    current_close,
                    atr,
                    prec,
                    [
                        f"Stochastic({k_per}) trend-pullback cross aligned < EMA50",
                        f"K={k_val:.1f} crossed below D={d_val:.1f}",
                    ],
                    macro_regime,
                )
        return True, signal

    # Archetype 10: Pinbar / Rejection Swings / Star Reversals / Sweep-Reenters
    if (
        "pinbar" in name_lower
        or "rejection_swing" in name_lower
        or "star_reversal" in name_lower
        or "sweep_reenter" in name_lower
    ):
        signal = None
        if (
            current_high >= ctx.swing_high12 - (0.15 * atr)
            and ctx.upper_wick >= 1.6 * max(ctx.candle_body, 0.08 * atr)
            and current_close < current_open
        ):
            signal = ctx.create_signal(
                spec,
                "SELL",
                current_close,
                atr,
                prec,
                [
                    f"Liquidity grab & rejection wick ({ctx.upper_wick:.{prec}f} >= 1.6x body) at swing high ({ctx.swing_high12:.{prec}f})",
                    "Bearish confirmation close below open",
                ],
                macro_regime,
            )
        elif (
            current_low <= ctx.swing_low12 + (0.15 * atr)
            and ctx.lower_wick >= 1.6 * max(ctx.candle_body, 0.08 * atr)
            and current_close > current_open
        ):
            signal = ctx.create_signal(
                spec,
                "BUY",
                current_close,
                atr,
                prec,
                [
                    f"Liquidity grab & rejection wick ({ctx.lower_wick:.{prec}f} >= 1.6x body) at swing low ({ctx.swing_low12:.{prec}f})",
                    "Bullish confirmation close above open",
                ],
                macro_regime,
            )
        return True, signal

    # Archetype 11: Consecutive Candle Exhaustion / Fade / Multi-Bar Reversals
    if "consec" in name_lower or "consecutive" in name_lower or "two_bar" in name_lower or "three_bar" in name_lower:
        signal = None
        m_con = re.search(r"(\d+)bar", name_lower)
        consec_target = int(m_con.group(1)) if m_con else 3
        prior_bars = ctx.bars[-consec_target - 1 : -1] if len(ctx.bars) >= consec_target + 1 else []
        all_prior_bull = len(prior_bars) >= consec_target and all(
            float(b.get("close", 0.0)) > float(b.get("open", 0.0)) for b in prior_bars
        )
        all_prior_bear = len(prior_bars) >= consec_target and all(
            float(b.get("close", 0.0)) < float(b.get("open", 0.0)) for b in prior_bars
        )

        if all_prior_bull and current_close < current_open:
            signal = ctx.create_signal(
                spec,
                "SELL",
                current_close,
                atr,
                prec,
                [
                    f"{consec_target}-bar bullish streak exhaustion",
                    f"Reversal candle confirmed ({current_close:.{prec}f} < {current_open:.{prec}f})",
                ],
                macro_regime,
            )
        elif all_prior_bear and current_close > current_open:
            signal = ctx.create_signal(
                spec,
                "BUY",
                current_close,
                atr,
                prec,
                [
                    f"{consec_target}-bar bearish streak exhaustion",
                    f"Reversal candle confirmed ({current_close:.{prec}f} > {current_open:.{prec}f})",
                ],
                macro_regime,
            )
        return True, signal

    # Archetype 12: Fair Value Gap (FVG) Retests & Mitigation
    if "fvg" in name_lower:
        signal = None
        has_bull_fvg = len(ctx.bars) >= 4 and float(ctx.bars[-2].get("low", 0.0)) > float(ctx.bars[-4].get("high", 0.0))
        has_bear_fvg = len(ctx.bars) >= 4 and float(ctx.bars[-2].get("high", 0.0)) < float(ctx.bars[-4].get("low", 0.0))
        if has_bull_fvg and current_low <= float(ctx.bars[-2].get("low", 0.0)) and current_close > current_open:
            signal = ctx.create_signal(
                spec,
                "BUY",
                current_close,
                atr,
                prec,
                [
                    "Bullish Fair Value Gap (FVG) retest & mitigation bounce",
                    f"H1 close ({current_close:.{prec}f}) confirmed institutional demand",
                ],
                macro_regime,
            )
        elif has_bear_fvg and current_high >= float(ctx.bars[-2].get("high", 0.0)) and current_close < current_open:
            signal = ctx.create_signal(
                spec,
                "SELL",
                current_close,
                atr,
                prec,
                [
                    "Bearish Fair Value Gap (FVG) retest & mitigation rejection",
                    f"H1 close ({current_close:.{prec}f}) confirmed institutional supply",
                ],
                macro_regime,
            )
        return True, signal

    # Archetype 13: Average Daily Range (ADR) Extreme Fade & Exhaustion
    if "adr" in name_lower:
        signal = None
        day_high = max(ctx.highs[-14:]) if len(ctx.highs) >= 14 else current_high
        day_low = min(ctx.lows[-14:]) if len(ctx.lows) >= 14 else current_low
        day_span = day_high - day_low
        is_adr_exhausted = day_span >= 0.85 * (atr * 4.0)

        if (
            is_adr_exhausted
            and current_high >= day_high - (0.1 * atr)
            and ctx.rsi >= 65
            and current_close < current_open
        ):
            signal = ctx.create_signal(
                spec,
                "SELL",
                current_close,
                atr,
                prec,
                [
                    f"Intraday Range Exhaustion ({day_span:.{prec}f} >= 85% expected ADR)",
                    f"RSI overbought ({ctx.rsi:.1f}) with bearish reversal close",
                ],
                macro_regime,
            )
        elif (
            is_adr_exhausted and current_low <= day_low + (0.1 * atr) and ctx.rsi <= 35 and current_close > current_open
        ):
            signal = ctx.create_signal(
                spec,
                "BUY",
                current_close,
                atr,
                prec,
                [
                    f"Intraday Range Exhaustion ({day_span:.{prec}f} >= 85% expected ADR)",
                    f"RSI oversold ({ctx.rsi:.1f}) with bullish reversal close",
                ],
                macro_regime,
            )
        return True, signal

    return False, None
