from __future__ import annotations

import logging
import math
from datetime import datetime, timezone
from typing import Any, Optional

import numpy as np
import pandas as pd

import monika.core.primitives.clock as clock
from monika.application.analysis.strategies.base_strategy import EdgeSignal, EdgeStrategy
from monika.application.analysis.strategies.registry import StrategyRegistry
from monika.domain.indicators.classic import compute_adx
from monika.domain.market.instrument_identity import resolve_instrument_identity

logger = logging.getLogger("TradingAgent.MetalsDonchianTrend")


@StrategyRegistry.register
class MetalsDonchianTrendStrategy(EdgeStrategy):
    """
    H4 Donchian(20) Breakout Trend-Following for XAUUSD and XAGUSD.
    Causal signal on H4 close > Donchian(20) shift(1) aligned with D1 Close > D1 EMA20,
    skipping 20-00 UTC rollover hours & gaps > 0.5*ATR, SL = 1.5*H4_ATR, TP = 5.0*SL,
    managed via H4 EMA20 trailing (1.2R trigger).
    """

    strategy_id: str = "metals_donchian_trend"
    applicable_symbols: set[str] = {"XAUUSD", "XAGUSD"}
    compatible_regimes: set[str] = {"ALL"}
    factor_family: str = "trend_metals"
    entry_timeframe: str = "H4"
    min_sample_size: int = 30

    def __init__(self, settings: Optional[dict[str, Any]] = None, *args: Any, **kwargs: Any) -> None:
        super().__init__(settings or {}, *args, **kwargs)
        self.donchian_period: int = int(self.cfg.get("donchian_period", 20))
        self.trail_trigger_r: float = float(self.cfg.get("trail_trigger_r", 1.2))
        self.max_hold_hours: float = float(self.cfg.get("max_hold_hours", 192.0))
        self.adx_min: float = float(self.cfg.get("adx_min", 0.0))
        self.er_min: float = float(self.cfg.get("er_min", 0.0))

    def _effective_symbols(self) -> set[str]:
        cfg_syms = self.cfg.get("applicable_symbols")
        if isinstance(cfg_syms, (list, tuple, set)) and cfg_syms:
            return {str(s).strip().upper() for s in cfg_syms if s}
        return set(self.applicable_symbols)

    @staticmethod
    def _invalid(symbol: str, reason: str) -> EdgeSignal:
        return EdgeSignal(
            strategy_id="metals_donchian_trend",
            symbol=symbol,
            direction=None,
            valid=False,
            confidence=0.0,
            factor_family="trend_metals",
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
            return self._invalid(symbol, f"{symbol} not in metals Donchian trend universe")

        now = as_of or clock.now()
        utc_now = now.replace(tzinfo=timezone.utc) if now.tzinfo is None else now.astimezone(timezone.utc)

        ident = resolve_instrument_identity(sym_up)
        # Skip daily rollover / thin illiquid transition hours 20:00-23:59 UTC for non-24/7 assets
        if not ident.is_24_7 and utc_now.hour in (20, 21, 22, 23):
            return self._invalid(symbol, f"Skipped rollover/thin liquidity window ({utc_now.hour:02d}:00 UTC)")

        don_period = int(self.cfg.get("donchian_period", self.donchian_period))
        h4_bars = await self.get_historical_candles(
            session, sym_up, "H4", don_period + 30, as_of=utc_now, closed_only=True
        )
        d1_bars = await self.get_historical_candles(session, sym_up, "D1", 40, as_of=utc_now, closed_only=True)

        cur_h4_cutoff = EdgeStrategy._closed_before_cutoff(utc_now, "H4", sym_up)
        closed_h4 = [
            b
            for b in h4_bars
            if ((bt := EdgeStrategy.parse_candle_utc(b.get("timestamp"))) is None or bt < cur_h4_cutoff)
        ]
        cur_d1_cutoff = EdgeStrategy._closed_before_cutoff(utc_now, "D1", sym_up)
        closed_d1 = [
            b
            for b in d1_bars
            if ((bt := EdgeStrategy.parse_candle_utc(b.get("timestamp"))) is None or bt < cur_d1_cutoff)
        ]

        if len(closed_h4) < don_period + 3 or len(closed_d1) < 22:
            return self._invalid(
                symbol,
                f"Insufficient closed bars (H4={len(closed_h4)}, D1={len(closed_d1)})",
            )

        h4_atr = EdgeStrategy.compute_atr(closed_h4[-25:], period=14)
        if h4_atr <= 0.0:
            return self._invalid(symbol, "Zero ATR on H4 bars")

        # Causal gap check on trigger bar
        sig_bar = closed_h4[-1]
        prev_bar = closed_h4[-2]
        gap = abs(float(sig_bar.open) - float(prev_bar.close))
        if gap > 0.50 * h4_atr:
            return self._invalid(symbol, f"H4 breakout gap {gap:.3f} > 0.50*H4_ATR")

        # True Donchian shift(1) window strictly BEFORE trigger bar sig_bar
        lookback_win = closed_h4[-(don_period + 1) : -1]
        prev_win = closed_h4[-(don_period + 2) : -2]
        don_high = max(float(b.high) for b in lookback_win)
        don_low = min(float(b.low) for b in lookback_win)
        prev_don_high = max(float(b.high) for b in prev_win)
        prev_don_low = min(float(b.low) for b in prev_win)

        d1_closes = [float(b.close) for b in closed_d1]
        d1_ema20 = EdgeStrategy.compute_ema(d1_closes, 20)
        d1_last = float(d1_closes[-1])

        sig_close = float(sig_bar.close)
        prev_close = float(prev_bar.close)
        direction: Optional[str] = None
        if sig_close > don_high and prev_close <= prev_don_high and d1_last > d1_ema20:
            direction = "buy"
        elif sig_close < don_low and prev_close >= prev_don_low and d1_last < d1_ema20:
            direction = "sell"

        if direction is None:
            return self._invalid(symbol, f"No fresh H4 Donchian({don_period}) breakout aligned with D1 EMA20")

        # Optional trend-quality gates (ADX14 & Kaufman Efficiency Ratio) for multi-asset expansion
        adx_min = float(self.cfg.get("adx_min", self.adx_min))
        if adx_min > 0.0:
            h4_slice = closed_h4[-45:]
            adx_s, _, _ = compute_adx(
                pd.Series([float(b.high) for b in h4_slice], dtype=float),
                pd.Series([float(b.low) for b in h4_slice], dtype=float),
                pd.Series([float(b.close) for b in h4_slice], dtype=float),
                period=14,
            )
            adx_val = float(adx_s.iloc[-1]) if len(adx_s) > 0 else 0.0
            if not math.isfinite(adx_val) or adx_val < adx_min:
                return self._invalid(symbol, f"H4 ADX14 {adx_val:.1f} below adx_min {adx_min:.1f}")

        er_min = float(self.cfg.get("er_min", self.er_min))
        if er_min > 0.0:
            er_closes = [float(b.close) for b in closed_h4[-(don_period + 1) :]]
            path_sum = sum(abs(er_closes[i] - er_closes[i - 1]) for i in range(1, len(er_closes)))
            er_val = (abs(er_closes[-1] - er_closes[0]) / path_sum) if path_sum > 1e-12 else 0.0
            if er_val < er_min:
                return self._invalid(symbol, f"H4 Efficiency Ratio {er_val:.2f} below er_min {er_min:.2f}")

        digits = 3 if sym_up == "XAGUSD" else int(ident.digits)
        sl_dist = 1.5 * h4_atr
        tp_dist = 5.0 * sl_dist
        entry_px = round(sig_close, digits)
        if direction == "buy":
            sl = round(entry_px - sl_dist, digits)
            tp = round(entry_px + tp_dist, digits)
        else:
            sl = round(entry_px + sl_dist, digits)
            tp = round(entry_px - tp_dist, digits)

        if sl <= 0.0 or tp <= 0.0:
            return self._invalid(symbol, f"Degenerate SL/TP calculated (sl={sl}, tp={tp})")

        trail_trigger_r = float(self.cfg.get("trail_trigger_r", self.trail_trigger_r))
        max_hold_hours = float(self.cfg.get("max_hold_hours", self.max_hold_hours))

        return EdgeSignal(
            strategy_id=self.strategy_id,
            symbol=sym_up,
            direction=direction,
            valid=True,
            confidence=0.80,
            entry_price=entry_px,
            stop_loss=sl,
            take_profit=tp,
            max_hold_minutes=int(max_hold_hours * 60),
            ttl_minutes=120,
            factor_family=self.factor_family,
            exit_style="metals_h4_ema20_trail",
            rationale=(
                f"H4 Donchian({don_period}) {direction.upper()} breakout @ {entry_px:.{digits}f} "
                f"(D1 Close {d1_last:.{digits}f} vs EMA20 {d1_ema20:.{digits}f})"
            ),
            tags=["trend", "metals", "donchian_h4"],
            meta={
                "macro_gate_exempt": True,
                "pretrade_profile": "metals_h4_don20",
                "atr": round(h4_atr, 4),
                "trailing_override": {
                    "mode": "metals_h4_ema20_trail",
                    "trail_trigger_r": trail_trigger_r,
                    "trail_ema_period": 20,
                    "trail_atr_mult": 0.5,
                    "max_hold_hours": max_hold_hours,
                    "skip_trade_plan": True,
                    "exempt_friday_close": True,
                    "exempt_usd_news_close": True,
                },
            },
        )
