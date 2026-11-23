"""
Deterministic Playbook Signal Screener Engine.

Evaluates multi-asset empirical trading playbooks against active price bars,
technical indicators, and session timings in pure Python.
Operates deterministically (<1ms) to eliminate LLM arithmetic hallucinations
and provide grounded quantitative confluence signals to Stage 2 analysis.
"""

from __future__ import annotations

from datetime import datetime, timezone
import logging
import math
from typing import Any, Dict, List, Optional, Set, Tuple

import pandas as pd

from monika.domain.indicators.classic import (
    compute_atr as canonical_compute_atr,
    compute_bollinger_bands as canonical_compute_bollinger_bands,
    compute_donchian_channels as canonical_compute_donchian_channels,
    compute_moving_averages as canonical_compute_moving_averages,
    compute_rsi as canonical_compute_rsi,
    compute_stochastic as canonical_compute_stochastic,
    compute_supertrend as canonical_compute_supertrend,
)
from monika.domain.market._playbook_matchers import (
    PlaybookEvalContext,
    match_session_and_breakout_archetypes,
    match_technical_archetypes,
)
from monika.domain.market._playbook_models import (
    PlaybookRegistry,
    PlaybookRepositoryProtocol,
    PlaybookScreeningReport,
    PlaybookSpec,
    PlaybookTriggerSignal,
)

logger = logging.getLogger(__name__)


class PlaybookScreener:
    """
    Deterministic quantitative signal screener.
    Screens active bars against symbol playbooks and computes calibrated orders.
    """

    @classmethod
    def compute_atr(cls, bars: List[Dict[str, Any]], period: int = 14) -> Optional[float]:
        """Compute Wilder's ATR using canonical domain indicators; returns None if missing or non-positive."""
        if not bars:
            return None
        if len(bars) < period + 1:
            ranges = [float(b.get("high", 0.0)) - float(b.get("low", 0.0)) for b in bars]
            val = float(sum(ranges) / len(ranges)) if ranges else 0.0
            return val if math.isfinite(val) and val > 0 else None

        highs = pd.Series([float(b.get("high", 0.0)) for b in bars], dtype=float)
        lows = pd.Series([float(b.get("low", 0.0)) for b in bars], dtype=float)
        closes = pd.Series([float(b.get("close", 0.0)) for b in bars], dtype=float)
        atr_series = canonical_compute_atr(highs, lows, closes, period=period)
        if not atr_series.empty:
            val = float(atr_series.iloc[-1])
            if math.isfinite(val) and val > 0:
                return val
        return None

    @classmethod
    def compute_ema(cls, values: List[float], period: int) -> float:
        """Compute Exponential Moving Average via canonical domain indicators."""
        if not values:
            return 0.0
        if len(values) < period:
            return float(sum(values) / len(values))
        ma_map = canonical_compute_moving_averages(
            pd.Series(values, dtype=float),
            sma_periods=(),
            ema_periods=(period,),
        )
        ema_series = ma_map.get(f"EMA_{period}")
        if ema_series is not None and not ema_series.empty:
            val = float(ema_series.iloc[-1])
            if math.isfinite(val):
                return val
        return float(sum(values) / len(values))

    @classmethod
    def compute_rsi(cls, closes: List[float], period: int = 14) -> float:
        """Compute Relative Strength Index via canonical domain indicators."""
        if len(closes) < period + 1:
            return 50.0
        rsi_series = canonical_compute_rsi(pd.Series(closes, dtype=float), period=period)
        if not rsi_series.empty:
            val = float(rsi_series.iloc[-1])
            if math.isfinite(val):
                return val
        return 50.0

    @classmethod
    def compute_stoch(
        cls,
        closes: List[float],
        highs: List[float],
        lows: List[float],
        k_period: int = 14,
        d_period: int = 3,
    ) -> Tuple[float, float]:
        """Compute Fast/Slow Stochastic Oscillator (%K, %D) via canonical domain indicators."""
        if len(closes) < k_period + d_period:
            return 50.0, 50.0
        k_series, d_series = canonical_compute_stochastic(
            pd.Series(highs, dtype=float),
            pd.Series(lows, dtype=float),
            pd.Series(closes, dtype=float),
            k_period=k_period,
            d_period=d_period,
        )
        if not k_series.empty and not d_series.empty:
            k_val = float(k_series.iloc[-1])
            d_val = float(d_series.iloc[-1])
            if math.isfinite(k_val) and math.isfinite(d_val):
                return k_val, d_val
        return 50.0, 50.0

    @classmethod
    def _match_momentum_and_regime_archetypes(
        cls,
        spec: PlaybookSpec,
        name_lower: str,
        ctx: PlaybookEvalContext,
    ) -> Optional[PlaybookTriggerSignal]:
        """Evaluate Archetypes 14-17 (Supertrend, RSI Extreme, ATR Impulse, and Regime fallbacks)."""
        prec = ctx.prec
        atr = ctx.atr
        current_close = ctx.current_close
        current_open = ctx.current_open
        current_high = ctx.current_high
        current_low = ctx.current_low
        macro_regime = ctx.macro_regime

        # Archetype 14: Supertrend Trend Bounce
        if "supertrend" in name_lower:
            st_series, st_dir_series = canonical_compute_supertrend(
                pd.Series(ctx.highs, dtype=float),
                pd.Series(ctx.lows, dtype=float),
                pd.Series(ctx.closes, dtype=float),
                period=10,
                multiplier=3.0,
            )
            st_val = (
                float(st_series.iloc[-1])
                if not st_series.empty and math.isfinite(float(st_series.iloc[-1]))
                else ctx.ema50
            )
            st_dir = int(st_dir_series.iloc[-1]) if not st_dir_series.empty else (1 if current_close > st_val else -1)
            if (
                st_dir >= 0
                and current_close > st_val
                and current_low <= st_val + (0.25 * atr)
                and current_close > current_open
            ):
                return cls._create_signal(
                    spec,
                    "BUY",
                    current_close,
                    atr,
                    prec,
                    [
                        f"Supertrend dynamic trendline support held ({st_val:.{prec}f})",
                        "Bullish continuation impulse close",
                    ],
                    macro_regime,
                )
            if (
                st_dir <= 0
                and current_close < st_val
                and current_high >= st_val - (0.25 * atr)
                and current_close < current_open
            ):
                return cls._create_signal(
                    spec,
                    "SELL",
                    current_close,
                    atr,
                    prec,
                    [
                        f"Supertrend dynamic trendline resistance held ({st_val:.{prec}f})",
                        "Bearish continuation impulse close",
                    ],
                    macro_regime,
                )
            return None

        # Archetype 15: RSI Extreme Reversal
        if "rsi_extreme_reversal" in name_lower or "rsi_trend_pullback" in name_lower:
            if ctx.rsi >= 70 and current_close < current_open:
                return cls._create_signal(
                    spec,
                    "SELL",
                    current_close,
                    atr,
                    prec,
                    [
                        f"RSI Overbought Extreme ({ctx.rsi:.1f} >= 70)",
                        f"Bearish confirmation close ({current_close:.{prec}f} < {current_open:.{prec}f})",
                    ],
                    macro_regime,
                )
            if ctx.rsi <= 30 and current_close > current_open:
                return cls._create_signal(
                    spec,
                    "BUY",
                    current_close,
                    atr,
                    prec,
                    [
                        f"RSI Oversold Extreme ({ctx.rsi:.1f} <= 30)",
                        f"Bullish confirmation close ({current_close:.{prec}f} > {current_open:.{prec}f})",
                    ],
                    macro_regime,
                )
            return None

        # Archetype 16: ATR Volatility Impulse
        if "atr_impulse" in name_lower:
            bar_range = current_high - current_low
            if bar_range >= 1.5 * atr and ctx.current_vol >= 1.2 * ctx.avg_vol20:
                if current_close > current_open and current_close > ctx.ema50:
                    return cls._create_signal(
                        spec,
                        "BUY",
                        current_close,
                        atr,
                        prec,
                        [
                            f"ATR Volatility Expansion bar ({bar_range:.{prec}f} >= 1.5x ATR {atr:.{prec}f})",
                            f"Volume surge ({ctx.current_vol:.0f} >= 1.2x avg {ctx.avg_vol20:.0f}) with trend alignment > EMA50",
                        ],
                        macro_regime,
                    )
                if current_close < current_open and current_close < ctx.ema50:
                    return cls._create_signal(
                        spec,
                        "SELL",
                        current_close,
                        atr,
                        prec,
                        [
                            f"ATR Volatility Expansion bar ({bar_range:.{prec}f} >= 1.5x ATR {atr:.{prec}f})",
                            f"Volume surge ({ctx.current_vol:.0f} >= 1.2x avg {ctx.avg_vol20:.0f}) with trend alignment < EMA50",
                        ],
                        macro_regime,
                    )
            return None

        # Archetype 17: General Trend / Breakout / Reversion Fallback Matching
        if spec.regime == "breakout":
            if current_close > ctx.donchian_high20 and current_close > current_open:
                return cls._create_signal(
                    spec,
                    "BUY",
                    current_close,
                    atr,
                    prec,
                    [f"Breakout regime match: New 20-bar high ({ctx.donchian_high20:.{prec}f})"],
                    macro_regime,
                )
            if current_close < ctx.donchian_low20 and current_close < current_open:
                return cls._create_signal(
                    spec,
                    "SELL",
                    current_close,
                    atr,
                    prec,
                    [f"Breakout regime match: New 20-bar low ({ctx.donchian_low20:.{prec}f})"],
                    macro_regime,
                )
        elif spec.regime == "trending":
            if current_close > ctx.ema50 and current_close > current_open and ctx.ema21 > ctx.ema50:
                return cls._create_signal(
                    spec,
                    "BUY",
                    current_close,
                    atr,
                    prec,
                    [f"Trend regime alignment: Close ({current_close:.{prec}f}) > EMA50 and EMA21 > EMA50"],
                    macro_regime,
                )
            if current_close < ctx.ema50 and current_close < current_open and ctx.ema21 < ctx.ema50:
                return cls._create_signal(
                    spec,
                    "SELL",
                    current_close,
                    atr,
                    prec,
                    [f"Trend regime alignment: Close ({current_close:.{prec}f}) < EMA50 and EMA21 < EMA50"],
                    macro_regime,
                )
        elif spec.regime == "mean_reverting":
            if current_low <= ctx.donchian_low20 + (0.35 * atr) and current_close > current_open and ctx.rsi <= 42:
                return cls._create_signal(
                    spec,
                    "BUY",
                    current_close,
                    atr,
                    prec,
                    [f"Mean-reverting support bounce: Low near 20-bar low, RSI oversold ({ctx.rsi:.1f} <= 42)"],
                    macro_regime,
                )
            if current_high >= ctx.donchian_high20 - (0.35 * atr) and current_close < current_open and ctx.rsi >= 58:
                return cls._create_signal(
                    spec,
                    "SELL",
                    current_close,
                    atr,
                    prec,
                    [
                        f"Mean-reverting resistance rejection: High near 20-bar high, RSI overbought ({ctx.rsi:.1f} >= 58)"
                    ],
                    macro_regime,
                )
        return None

    @classmethod
    def screen(
        cls,
        symbol: str,
        bars: List[Dict[str, Any]],
        indicators: Optional[Dict[str, Any]] = None,
        now_utc: Optional[datetime] = None,
        macro_regime: Optional[str] = None,
        cooldown_playbooks: Optional[Set[str]] = None,
        specs: Optional[List[PlaybookSpec]] = None,
    ) -> PlaybookScreeningReport:
        """
        Screen the latest bars for symbol against empirical playbooks.
        Fail closed: returns empty report if bars are insufficient or data is corrupt.
        """
        sym_clean = symbol.strip().upper()
        now = now_utc or datetime.now(timezone.utc)
        cooldowns = cooldown_playbooks or set()

        resolved_specs = list(specs) if specs is not None else PlaybookRegistry.load_playbooks_for_symbol(sym_clean)
        legacy_count = sum(1 for s in resolved_specs if getattr(s, "legacy_unvalidated", False))
        report = PlaybookScreeningReport(
            symbol=sym_clean,
            evaluated_at=now,
            total_evaluated=len(resolved_specs),
            legacy_unvalidated_count=legacy_count,
        )

        if len(bars) < 10:
            logger.debug(f"[{sym_clean}] Insufficient bars ({len(bars)}) for playbook screening.")
            return report

        closes = [float(b.get("close", 0.0)) for b in bars]
        highs = [float(b.get("high", 0.0)) for b in bars]
        lows = [float(b.get("low", 0.0)) for b in bars]
        opens = [float(b.get("open", 0.0)) for b in bars]
        volumes = [float(b.get("tick_volume", b.get("volume", 0.0))) for b in bars]

        current_close = closes[-1]
        current_open = opens[-1]
        current_high = highs[-1]
        current_low = lows[-1]
        current_vol = volumes[-1]

        if current_close <= 0:
            return report

        ind_dict = indicators or {}
        raw_atr = ind_dict.get("atr_14")
        if raw_atr is None:
            raw_atr = ind_dict.get("atr")
        atr_val: Optional[float] = None
        if raw_atr is not None:
            try:
                cand_atr = float(raw_atr)
                if math.isfinite(cand_atr) and cand_atr > 0:
                    atr_val = cand_atr
            except TypeError, ValueError:
                atr_val = None
        if atr_val is None:
            atr_val = cls.compute_atr(bars, 14)
        if atr_val is None or not math.isfinite(atr_val) or atr_val <= 0:
            return report
        atr = atr_val

        rsi = float(ind_dict.get("rsi_14") or ind_dict.get("rsi") or cls.compute_rsi(closes, 14))
        ema9 = cls.compute_ema(closes, 9)
        ema20 = cls.compute_ema(closes, 20)
        ema21 = cls.compute_ema(closes, 21)
        ema34 = cls.compute_ema(closes, 34)
        ema40 = cls.compute_ema(closes, 40)
        ema50 = cls.compute_ema(closes, 50)
        ema200 = cls.compute_ema(closes, 200)
        avg_vol20 = sum(volumes[-20:]) / max(1.0, len(volumes[-20:])) if len(volumes) >= 5 else 1.0

        hour_utc = now.hour
        pre_london_bars = bars[-8:-1] if len(bars) >= 8 else bars[:-1]
        pre_london_high = max([float(b.get("high", 0.0)) for b in pre_london_bars]) if pre_london_bars else current_high
        pre_london_low = min([float(b.get("low", 0.0)) for b in pre_london_bars]) if pre_london_bars else current_low

        def _get_donchian(p_bars: int) -> Tuple[float, float]:
            p = max(2, min(p_bars, len(highs) - 1))
            if len(highs) >= p + 1:
                up_s, _mid_s, low_s = canonical_compute_donchian_channels(
                    pd.Series(highs[:-1], dtype=float),
                    pd.Series(lows[:-1], dtype=float),
                    pd.Series(closes[:-1], dtype=float),
                    window=p,
                )
                if not up_s.empty and not low_s.empty:
                    dh_val = float(up_s.iloc[-1])
                    dl_val = float(low_s.iloc[-1])
                    if math.isfinite(dh_val) and math.isfinite(dl_val):
                        return dh_val, dl_val
            h_win = highs[:-1]
            l_win = lows[:-1]
            return (max(h_win) if h_win else current_high), (min(l_win) if l_win else current_low)

        donchian_high20, donchian_low20 = _get_donchian(20)

        std20 = max(atr, 1e-4)
        if len(closes) >= 20:
            upper_1s, mid_1s, _, _, _ = canonical_compute_bollinger_bands(
                pd.Series(closes, dtype=float),
                period=20,
                std_dev=1.0,
            )
            if not upper_1s.empty and not mid_1s.empty:
                cand_std = float(upper_1s.iloc[-1] - mid_1s.iloc[-1])
                if math.isfinite(cand_std) and cand_std > 0:
                    std20 = cand_std

        stoch14_k, stoch14_d = cls.compute_stoch(closes, highs, lows, 14, 3)

        upper_wick = current_high - max(current_open, current_close)
        lower_wick = min(current_open, current_close) - current_low
        candle_body = abs(current_close - current_open)
        swing_high12 = max(highs[-13:-1]) if len(highs) >= 13 else current_high
        swing_low12 = min(lows[-13:-1]) if len(lows) >= 13 else current_low

        from monika.domain.risk.instruments.instruments import get_instrument_spec

        inst_spec = get_instrument_spec(sym_clean)
        prec = int(inst_spec.digits) if inst_spec is not None else 4

        ctx = PlaybookEvalContext(
            bars=bars,
            closes=closes,
            highs=highs,
            lows=lows,
            opens=opens,
            volumes=volumes,
            current_close=current_close,
            current_open=current_open,
            current_high=current_high,
            current_low=current_low,
            current_vol=current_vol,
            atr=atr,
            rsi=rsi,
            ema9=ema9,
            ema20=ema20,
            ema21=ema21,
            ema34=ema34,
            ema40=ema40,
            ema50=ema50,
            ema200=ema200,
            avg_vol20=avg_vol20,
            hour_utc=hour_utc,
            pre_london_high=pre_london_high,
            pre_london_low=pre_london_low,
            donchian_high20=donchian_high20,
            donchian_low20=donchian_low20,
            std20=std20,
            stoch14_k=stoch14_k,
            stoch14_d=stoch14_d,
            upper_wick=upper_wick,
            lower_wick=lower_wick,
            candle_body=candle_body,
            swing_high12=swing_high12,
            swing_low12=swing_low12,
            prec=prec,
            macro_regime=macro_regime,
            get_donchian=_get_donchian,
            compute_ema=cls.compute_ema,
            compute_stoch=cls.compute_stoch,
            create_signal=cls._create_signal,
        )

        for spec in resolved_specs:
            name_lower = spec.name.lower()
            if spec.name in cooldowns or name_lower in cooldowns:
                report.cooldown_playbooks.append(spec.name)
                continue

            matched, signal = match_session_and_breakout_archetypes(spec, name_lower, ctx, report.monitoring_playbooks)
            if not matched:
                matched, signal = match_technical_archetypes(spec, name_lower, ctx)
            if not matched:
                signal = cls._match_momentum_and_regime_archetypes(spec, name_lower, ctx)

            if signal is not None:
                report.active_signals.append(signal)

        def _sort_key(s: PlaybookTriggerSignal) -> Tuple[int, float]:
            macro_score = 2 if s.macro_alignment == "ALIGNED" else (1 if s.macro_alignment == "NEUTRAL" else 0)
            return (macro_score, s.historical_pf)

        report.active_signals.sort(key=_sort_key, reverse=True)
        return report

    _MACRO_ALIGN_TABLE: Dict[str, Tuple[str, str]] = {
        "strong_dollar_expansion": ("OPPOSED", "ALIGNED"),
        "liquidity_contraction": ("OPPOSED", "ALIGNED"),
        "risk_on_expansion": ("ALIGNED", "OPPOSED"),
        "risk_on_bullish": ("ALIGNED", "OPPOSED"),
        "bullish": ("ALIGNED", "OPPOSED"),
        "risk_on": ("ALIGNED", "OPPOSED"),
        "weak_dollar": ("ALIGNED", "OPPOSED"),
        "expansion": ("ALIGNED", "OPPOSED"),
        "risk_off_bearish": ("OPPOSED", "ALIGNED"),
        "bearish": ("OPPOSED", "ALIGNED"),
        "risk_off": ("OPPOSED", "ALIGNED"),
        "strong_dollar": ("OPPOSED", "ALIGNED"),
        "contraction": ("OPPOSED", "ALIGNED"),
        "neutral": ("NEUTRAL", "NEUTRAL"),
        "unknown": ("NEUTRAL", "NEUTRAL"),
    }

    @classmethod
    def _create_signal(
        cls,
        spec: PlaybookSpec,
        direction: str,
        entry: float,
        atr: float,
        precision: int,
        reasons: List[str],
        macro_regime: Optional[str] = None,
    ) -> Optional[PlaybookTriggerSignal]:
        """Calculate calibrated SL, TP, and R:R parameters; fail closed on invalid ATR or levels."""
        if not math.isfinite(entry) or entry <= 0 or not math.isfinite(atr) or atr <= 0:
            return None

        sl_dist = max(atr * 0.5, spec.sl_atr_mult * atr)
        tp_dist = max(sl_dist * spec.min_rr, spec.tp_atr_mult * atr)

        if direction == "BUY":
            sl_price = round(entry - sl_dist, precision)
            tp_price = round(entry + tp_dist, precision)
            if sl_price <= 0 or sl_price >= entry or tp_price <= entry:
                return None
        else:
            sl_price = round(entry + sl_dist, precision)
            tp_price = round(entry - tp_dist, precision)
            if sl_price <= entry or tp_price <= 0 or tp_price >= entry:
                return None

        real_sl_dist = abs(entry - sl_price)
        real_tp_dist = abs(tp_price - entry)
        if real_sl_dist <= 0:
            return None
        rr = round(real_tp_dist / real_sl_dist, 2)

        macro_align = "NEUTRAL"
        if macro_regime:
            m_key = str(macro_regime).strip().lower().replace("-", "_").replace(" ", "_")
            pair = cls._MACRO_ALIGN_TABLE.get(m_key)
            if pair is not None:
                macro_align = pair[0] if direction == "BUY" else pair[1]

        base_conf = 0.70 + min(0.20, (spec.profit_factor - 1.0) * 0.15)
        if macro_align == "ALIGNED":
            base_conf = min(0.95, base_conf + 0.10)
        elif macro_align == "OPPOSED":
            base_conf = max(0.40, base_conf - 0.15)

        return PlaybookTriggerSignal(
            playbook_name=spec.name,
            symbol=spec.symbol,
            direction=direction,
            entry_price=round(entry, precision),
            sl_price=sl_price,
            tp_price=tp_price,
            sl_distance=round(real_sl_dist, precision),
            tp_distance=round(real_tp_dist, precision),
            rr_ratio=rr,
            max_hold_bars=spec.max_hold_bars,
            historical_pf=spec.profit_factor,
            historical_win_rate=spec.win_rate,
            historical_sharpe=spec.sharpe_ratio,
            historical_max_dd=spec.max_drawdown_pct,
            trigger_reasons=reasons,
            macro_alignment=macro_align,
            confidence=round(base_conf, 2),
            legacy_unvalidated=spec.legacy_unvalidated,
        )


__all__ = [
    "PlaybookRegistry",
    "PlaybookRepositoryProtocol",
    "PlaybookScreener",
    "PlaybookScreeningReport",
    "PlaybookSpec",
    "PlaybookTriggerSignal",
]
