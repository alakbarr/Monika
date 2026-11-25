from __future__ import annotations

import logging
import math
from datetime import datetime, timezone
from typing import Any, Optional

import numpy as np
import pandas as pd

import monika.core.primitives.clock as clock
from monika.application.analysis.strategies.base_strategy import EdgeSignal, EdgeStrategy
from monika.application.analysis.strategies.pretrade_gate import DEFAULT_ROUND_TRIP_COSTS
from monika.application.analysis.strategies.registry import StrategyRegistry
from monika.domain.indicators.classic import compute_adx
from monika.domain.market.instrument_identity import resolve_instrument_identity

logger = logging.getLogger("TradingAgent.CtaD1Trend")


@StrategyRegistry.register
class CtaD1TrendStrategy(EdgeStrategy):
    """
    Multi-Asset D1 Donchian(20) CTA Trend-Following with ADX(14) & D1 EMA(50) alignment.
    Strictly causal closed-D1 evaluation on orthogonal metals & crypto assets (XAUUSD, BTCUSD, SOLUSD, ETHUSD),
    SL = 2.0*D1_ATR14, TP = 5.0*SL, managed via EMA(20) trailing stop after 1.2R.
    """

    strategy_id: str = "cta_d1_trend"
    applicable_symbols: set[str] = {"XAUUSD", "BTCUSD", "SOLUSD", "ETHUSD"}
    compatible_regimes: set[str] = {"ALL"}
    factor_family: str = "trend_cta"
    entry_timeframe: str = "D1"
    min_sample_size: int = 30

    def __init__(self, settings: Optional[dict[str, Any]] = None, *args: Any, **kwargs: Any) -> None:
        super().__init__(settings or {}, *args, **kwargs)
        self.donchian_period: int = int(self.cfg.get("donchian_period", 20))
        self.adx_min: float = float(self.cfg.get("adx_min", 18.0))
        self.sl_atr_mult: float = float(self.cfg.get("sl_atr_mult", 2.0))
        self.tp_rr_mult: float = float(self.cfg.get("tp_rr_mult", 5.0))
        self.trail_trigger_r: float = float(self.cfg.get("trail_trigger_r", 1.2))
        self.max_hold_days: int = int(self.cfg.get("max_hold_days", 60))
        self.max_cost_to_sl_ratio: float = float(self.cfg.get("max_cost_to_sl_ratio", 0.12))

    def _effective_symbols(self) -> set[str]:
        cfg_syms = self.cfg.get("applicable_symbols")
        if isinstance(cfg_syms, (list, tuple, set)) and cfg_syms:
            return {str(s).strip().upper() for s in cfg_syms if s}
        return set(self.applicable_symbols)

    @staticmethod
    def _invalid(symbol: str, reason: str) -> EdgeSignal:
        return EdgeSignal(
            strategy_id="cta_d1_trend",
            symbol=symbol,
            direction=None,
            valid=False,
            confidence=0.0,
            factor_family="trend_cta",
            exit_style="metals_h4_ema20_trail",
            rationale=reason,
        )

    async def evaluate(
        self,
        session: Any,
        symbol: str,
        settings: Optional[dict[str, Any]] = None,
        as_of: Optional[datetime] = None,
    ) -> EdgeSignal:
        sym_up = (symbol or "").strip().upper()
        if sym_up not in self._effective_symbols():
            return self._invalid(symbol, f"{symbol} not in CTA D1 trend universe")

        now = as_of or clock.now()
        utc_now = now.replace(tzinfo=timezone.utc) if now.tzinfo is None else now.astimezone(timezone.utc)

        don_period = max(5, int(self.cfg.get("donchian_period", self.donchian_period)))
        d1_bars = await self.get_historical_candles(
            session, sym_up, "D1", max(don_period + 50, 75), as_of=utc_now, closed_only=True
        )
        cur_d1_cutoff = EdgeStrategy._closed_before_cutoff(utc_now, "D1", sym_up)
        closed_d1 = [
            b
            for b in d1_bars
            if ((bt := EdgeStrategy.parse_candle_utc(b.get("timestamp"))) is None or bt < cur_d1_cutoff)
        ]
        if len(closed_d1) < max(don_period + 3, 55):
            return self._invalid(symbol, f"Insufficient closed D1 bars ({len(closed_d1)})")

        highs = np.array([float(b.high) for b in closed_d1], dtype=float)
        lows = np.array([float(b.low) for b in closed_d1], dtype=float)
        closes = np.array([float(b.close) for b in closed_d1], dtype=float)
        if not (
            np.all(np.isfinite(highs))
            and np.all(np.isfinite(lows))
            and np.all(np.isfinite(closes))
            and np.all(closes > 0.0)
            and np.all(highs >= lows)
        ):
            return self._invalid(symbol, "Non-finite or invalid D1 OHLC data")

        d1_atr = EdgeStrategy.compute_atr(closed_d1[-30:], period=14)
        if not math.isfinite(d1_atr) or d1_atr <= 0.0:
            return self._invalid(symbol, "Zero or non-finite D1 ATR14")

        adx_series, _, _ = compute_adx(
            pd.Series(highs[-45:]), pd.Series(lows[-45:]), pd.Series(closes[-45:]), period=14
        )
        adx14 = float(adx_series.iloc[-1]) if len(adx_series) > 0 else 0.0
        adx_min = float(self.cfg.get("adx_min", self.adx_min))
        if not math.isfinite(adx14) or adx14 < adx_min:
            return self._invalid(symbol, f"D1 ADX14 {adx14:.1f} below threshold {adx_min:.1f}")

        d1_ema50 = EdgeStrategy.compute_ema([float(c) for c in closes], 50)
        lookback_high = float(np.max(highs[-(don_period + 1) : -1]))
        lookback_low = float(np.min(lows[-(don_period + 1) : -1]))
        prev_high = float(np.max(highs[-(don_period + 2) : -2]))
        prev_low = float(np.min(lows[-(don_period + 2) : -2]))

        sig_close = float(closes[-1])
        prev_close = float(closes[-2])
        direction: Optional[str] = None
        if sig_close > lookback_high and prev_close <= prev_high and sig_close > d1_ema50:
            direction = "buy"
        elif sig_close < lookback_low and prev_close >= prev_low and sig_close < d1_ema50:
            direction = "sell"

        if direction is None:
            return self._invalid(symbol, f"No fresh D1 Donchian({don_period}) breakout aligned with EMA50")

        sl_atr_mult = float(self.cfg.get("sl_atr_mult", self.sl_atr_mult))
        tp_rr_mult = float(self.cfg.get("tp_rr_mult", self.tp_rr_mult))
        sl_dist = sl_atr_mult * d1_atr
        rt_cost = float(DEFAULT_ROUND_TRIP_COSTS.get(sym_up, 0.0))
        max_cost_ratio = float(self.cfg.get("max_cost_to_sl_ratio", self.max_cost_to_sl_ratio))
        if rt_cost > 0.0 and (rt_cost / sl_dist) > max_cost_ratio:
            return self._invalid(symbol, f"Friction/SL ratio {rt_cost / sl_dist:.2%} exceeds {max_cost_ratio:.0%}")

        ident = resolve_instrument_identity(sym_up)
        entry_px = round(sig_close, int(ident.digits))
        try:
            sl, tp = EdgeStrategy.build_bracket(
                entry_price=entry_px,
                direction=direction,
                atr=d1_atr,
                atr_multiplier_sl=sl_atr_mult,
                risk_reward_ratio=tp_rr_mult,
                symbol=sym_up,
            )
        except ValueError as err:
            return self._invalid(symbol, f"Degenerate bracket: {err}")

        trail_trigger_r = float(self.cfg.get("trail_trigger_r", self.trail_trigger_r))
        max_hold_days = max(1, int(self.cfg.get("max_hold_days", self.max_hold_days)))
        confidence = round(min(0.92, 0.76 + max(0.0, (adx14 - adx_min) / 100.0)), 4)

        return EdgeSignal(
            strategy_id=self.strategy_id,
            symbol=sym_up,
            direction=direction,
            valid=True,
            confidence=confidence,
            entry_price=entry_px,
            stop_loss=sl,
            take_profit=tp,
            max_hold_minutes=max_hold_days * 1440,
            ttl_minutes=240,
            factor_family=self.factor_family,
            exit_style="metals_h4_ema20_trail",
            rationale=(
                f"D1 Donchian({don_period}) {direction.upper()} breakout @ {entry_px:.{int(ident.digits)}f} "
                f"(ADX14={adx14:.1f}, EMA50={d1_ema50:.{int(ident.digits)}f})"
            ),
            tags=["trend", "cta", "donchian_d1"],
            meta={
                "macro_gate_exempt": True,
                "pretrade_profile": "cta_d1_trend",
                "atr": round(d1_atr, 4),
                "adx14": round(adx14, 2),
                "ranking_score": round(adx14 / 100.0, 6),
                "trailing_override": {
                    "mode": "metals_h4_ema20_trail",
                    "trail_timeframe": "D1",
                    "trail_trigger_r": trail_trigger_r,
                    "trail_ema_period": 20,
                    "trail_atr_mult": 0.5,
                    "max_hold_hours": float(max_hold_days * 24),
                    "skip_trade_plan": True,
                    "exempt_friday_close": True,
                    "exempt_usd_news_close": True,
                },
            },
        )
