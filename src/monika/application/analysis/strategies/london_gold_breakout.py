"""Regime-gated London Open Breakout Strategy for Gold (XAUUSD exclusive)."""

from __future__ import annotations

from datetime import datetime, timezone
import logging
import math
from typing import Any, Dict, Optional

from monika.application.analysis.calculators.macro_regime_grounding import _extract_finite_series
from monika.application.analysis.strategies.base_strategy import EdgeSignal, EdgeStrategy
from monika.application.analysis.strategies.registry import StrategyRegistry
import monika.core.primitives.clock as clock
from monika.core.risk.trailing_math import LONDON_GOLD_INTRADAY_MODE
from monika.domain.ports.macro_data_port import get_macro_data_port

logger = logging.getLogger("TradingAgent.LondonGoldBreakout")


@StrategyRegistry.register
class LondonGoldBreakoutStrategy(EdgeStrategy):
    """Regime-gated London Open Breakout for XAUUSD (causal D1 ATR/close >= 1.35%, 14h / Fri 20:30 UTC cutoff)."""

    strategy_id: str = "london_gold_breakout"
    applicable_symbols: set = {"XAUUSD"}
    compatible_regimes: set = {
        "TREND",
        "STRONG_TREND",
        "BREAKOUT_EXPANSION",
        "EXPANDING_FAST",
        "VOLATILE_CHOP",
        "WEAK_TREND",
        "ALL",
    }
    factor_family: str = "breakout_metals"
    exit_style: str = LONDON_GOLD_INTRADAY_MODE
    min_sample_size: int = 12

    def __init__(self, settings: Optional[Dict[str, Any]] = None, *args: Any, **kwargs: Any) -> None:
        super().__init__(settings or {}, *args, **kwargs)
        self.sl_mult: float = float(self.param("sl_mult", 1.8))
        self.tp_mult: float = float(self.param("tp_mult", 3.2))
        raw_hold = int(self.param("max_hold_hours", 14))
        self.max_hold_hours: int = max(2, min(48, raw_hold))
        raw_atr_pct = float(self.param("min_d1_atr_pct", 0.0135))
        if not math.isfinite(raw_atr_pct) or not (0.002 <= raw_atr_pct <= 0.10):
            raise ValueError(f"london_gold_breakout.min_d1_atr_pct must be in [0.002, 0.10], got {raw_atr_pct!r}")
        self.min_d1_atr_pct: float = raw_atr_pct
        self.friday_close_utc: str = str(self.param("friday_close_utc", "20:30"))
        self.dxy_buy_max_ratio: float = float(self.param("dxy_buy_max_ratio", 1.015))
        self.dxy_sell_min_ratio: float = float(self.param("dxy_sell_min_ratio", 0.985))
        self.require_dxy_filter: bool = bool(self.param("require_dxy_filter", True))

    async def _check_dxy_regime(
        self, session: Any, direction: str, utc_now: datetime
    ) -> tuple[bool, float | None, str]:
        """Causal DXY/SMA50 filter: BUY requires <= 1.015, SELL requires >= 0.985."""
        if not self.require_dxy_filter:
            return True, None, "ok:dxy_filter_disabled"
        macro_port = get_macro_data_port(session)
        if macro_port is None:
            return False, None, "DXY regime filter unavailable: MacroDataPort missing (fail-closed)."
        dxy_rows = await macro_port.get_latest_dxy(limit=55, as_of=utc_now)
        dxy_vals = _extract_finite_series(dxy_rows)
        if len(dxy_vals) < 50:
            return False, None, f"Insufficient DXY history for SMA50 regime filter ({len(dxy_vals)} < 50)."
        dxy_sma50 = sum(dxy_vals[:50]) / 50.0
        dxy_ratio = dxy_vals[0] / dxy_sma50
        if direction == "buy" and dxy_ratio > self.dxy_buy_max_ratio:
            return False, dxy_ratio, f"DXY/SMA50 {dxy_ratio:.4f} > {self.dxy_buy_max_ratio:.3f} (BUY headwind)."
        if direction == "sell" and dxy_ratio < self.dxy_sell_min_ratio:
            return False, dxy_ratio, f"DXY/SMA50 {dxy_ratio:.4f} < {self.dxy_sell_min_ratio:.3f} (SELL headwind)."
        return True, dxy_ratio, "ok"

    async def _check_causal_d1_regime(self, session: Any, sym_up: str, utc_now: datetime) -> tuple[bool, float, str]:
        """Require causal closed D1 ATR(14)/close >= min_d1_atr_pct (fail-closed)."""
        d1_raw = await self.get_historical_candles(
            session=session, symbol=sym_up, timeframe="D1", limit=30, as_of=utc_now, closed_only=True
        )
        cutoff = EdgeStrategy._closed_before_cutoff(utc_now, "D1", sym_up)
        closed_d1 = []
        for bar in d1_raw or ():
            raw_ts = bar.get("timestamp") if isinstance(bar, dict) else getattr(bar, "timestamp", None)
            bt = self.parse_candle_utc(raw_ts)
            if bt is not None and bt < cutoff:
                closed_d1.append(bar)
        if len(closed_d1) < 16:
            return False, 0.0, f"Insufficient closed D1 bars for regime gate ({len(closed_d1)}<16)."
        window_d1 = closed_d1[-16:]
        d1_atr = EdgeStrategy.compute_atr(window_d1, period=14)
        last_bar = window_d1[-1]
        raw_close = last_bar["close"] if isinstance(last_bar, dict) else getattr(last_bar, "close", 0.0)
        d1_close = float(raw_close)
        if not (math.isfinite(d1_atr) and d1_atr > 0.0 and math.isfinite(d1_close) and d1_close > 0.0):
            return False, 0.0, "Invalid non-finite or non-positive D1 ATR/close (fail-closed)."
        d1_atr_pct = d1_atr / d1_close
        if not math.isfinite(d1_atr_pct) or d1_atr_pct < self.min_d1_atr_pct:
            return (
                False,
                d1_atr_pct,
                f"D1 volatility regime below floor ({d1_atr_pct * 100.0:.2f}% < {self.min_d1_atr_pct * 100.0:.2f}%).",
            )
        return True, d1_atr_pct, "ok"

    async def evaluate(
        self,
        session: Any,
        symbol: str,
        settings: Optional[Dict[str, Any]] = None,
        as_of: Optional[datetime] = None,
    ) -> EdgeSignal:
        del settings
        sym_up = str(symbol or "").strip().upper()
        if sym_up not in self.applicable_symbols:
            return EdgeSignal(
                strategy_id=self.strategy_id,
                symbol=symbol,
                direction=None,
                valid=False,
                confidence=0.0,
                rationale=f"Symbol {symbol} not applicable for {self.strategy_id}.",
                tags=["inapplicable_symbol"],
            )

        now = as_of or clock.now()
        utc_now = now.replace(tzinfo=timezone.utc) if now.tzinfo is None else now.astimezone(timezone.utc)
        # European / London Expansion window: strictly 06:00 - 09:59 UTC
        if utc_now.hour not in (6, 7, 8, 9):
            return EdgeSignal(
                strategy_id=self.strategy_id,
                symbol=symbol,
                direction=None,
                valid=False,
                confidence=0.0,
                rationale="Outside European / London expansion window (06:00 - 09:59 UTC).",
                tags=["outside_window"],
            )

        regime_ok, d1_atr_pct, regime_reason = await self._check_causal_d1_regime(session, sym_up, utc_now)
        if not regime_ok:
            return EdgeSignal(
                strategy_id=self.strategy_id,
                symbol=symbol,
                direction=None,
                valid=False,
                confidence=0.0,
                rationale=regime_reason,
                tags=["d1_vol_regime_filtered"],
            )

        candles = await self.get_historical_candles(
            session=session, symbol=sym_up, timeframe="H1", limit=40, as_of=utc_now, closed_only=True
        )
        if not candles or len(candles) < 25:
            return EdgeSignal(
                strategy_id=self.strategy_id,
                symbol=symbol,
                direction=None,
                valid=False,
                confidence=0.0,
                rationale="Insufficient historical candle data for Gold breakout evaluation.",
                tags=["insufficient_data"],
            )

        atr = self.compute_atr(candles, period=14)
        if not math.isfinite(atr) or atr <= 0.0:
            return EdgeSignal(
                strategy_id=self.strategy_id,
                symbol=symbol,
                direction=None,
                valid=False,
                confidence=0.0,
                rationale="Invalid ATR value calculated.",
                tags=["invalid_atr"],
            )

        # Asian session range: strictly today's UTC Asian hours (01:00 to 05:59 UTC) — NO stale fallback
        asia_candles = [
            c
            for c in candles[:-1]
            if (
                bt := self.parse_candle_utc(
                    c.get("timestamp") if isinstance(c, dict) else getattr(c, "timestamp", None)
                )
            )
            is not None
            and bt.date() == utc_now.date()
            and (1 <= bt.hour <= 5)
        ]
        if len(asia_candles) < 3:
            return EdgeSignal(
                strategy_id=self.strategy_id,
                symbol=symbol,
                direction=None,
                valid=False,
                confidence=0.0,
                rationale=(
                    f"Insufficient Asian session H1 bars for {utc_now.date().isoformat()} "
                    f"(found {len(asia_candles)}<3, fail-closed)."
                ),
                tags=["insufficient_asia_bars"],
            )

        curr = candles[-1]
        asian_highs = [float(c["high"] if isinstance(c, dict) else getattr(c, "high")) for c in asia_candles]
        asian_lows = [float(c["low"] if isinstance(c, dict) else getattr(c, "low")) for c in asia_candles]
        range_high = max(asian_highs)
        range_low = min(asian_lows)

        c_open = float(curr["open"] if isinstance(curr, dict) else getattr(curr, "open"))
        c_close = float(curr["close"] if isinstance(curr, dict) else getattr(curr, "close"))
        if not (math.isfinite(c_open) and math.isfinite(c_close) and c_close > 0.0):
            return EdgeSignal(
                strategy_id=self.strategy_id,
                symbol=symbol,
                direction=None,
                valid=False,
                confidence=0.0,
                rationale="Invalid non-finite candle OHLC.",
                tags=["invalid_ohlc"],
            )

        closes = [float(c["close"] if isinstance(c, dict) else getattr(c, "close")) for c in candles]
        ema_20 = self.compute_ema(closes, 20)

        direction: Optional[str] = None
        reasons: list[str] = []
        if c_close > range_high and c_close > c_open and c_close > ema_20:
            direction = "buy"
            reasons.append(
                f"Gold London Bullish Expansion: Close {c_close:.2f} > Asian High {range_high:.2f} & EMA20 {ema_20:.2f}"
            )
        elif c_close < range_low and c_close < c_open and c_close < ema_20:
            direction = "sell"
            reasons.append(
                f"Gold London Bearish Expansion: Close {c_close:.2f} < Asian Low {range_low:.2f} & EMA20 {ema_20:.2f}"
            )

        if not direction:
            return EdgeSignal(
                strategy_id=self.strategy_id,
                symbol=symbol,
                direction=None,
                valid=False,
                confidence=0.0,
                rationale=(
                    f"Gold price {c_close:.2f} within Asian range [{range_low:.2f}, {range_high:.2f}] "
                    "or unaligned with EMA20."
                ),
                tags=["no_breakout"],
            )

        dxy_ok, dxy_ratio, dxy_reason = await self._check_dxy_regime(session, direction, utc_now)
        if not dxy_ok:
            return EdgeSignal(
                strategy_id=self.strategy_id,
                symbol=symbol,
                direction=None,
                valid=False,
                confidence=0.0,
                rationale=dxy_reason,
                tags=["dxy_regime_filtered"],
            )

        sl_dist = self.sl_mult * atr
        tp_dist = self.tp_mult * atr
        entry_p = c_close
        sl_p = (entry_p - sl_dist) if direction == "buy" else (entry_p + sl_dist)
        tp_p = (entry_p + tp_dist) if direction == "buy" else (entry_p - tp_dist)

        return EdgeSignal(
            strategy_id=self.strategy_id,
            symbol=symbol,
            direction=direction,
            valid=True,
            confidence=0.85,
            entry_price=round(entry_p, 2),
            stop_loss=round(sl_p, 2),
            take_profit=round(tp_p, 2),
            max_hold_minutes=self.max_hold_hours * 60,
            ttl_minutes=120,
            factor_family=self.factor_family,
            rationale=" | ".join(reasons),
            tags=["gold_breakout", "london_open", "breakout_metals"],
            meta={
                "atr": atr,
                "d1_atr_pct": round(d1_atr_pct, 5),
                "dxy_sma50_ratio": round(dxy_ratio, 4) if dxy_ratio is not None else None,
                "regime": f"london_gold_{direction}_expansion",
                "asian_high": range_high,
                "asian_low": range_low,
                "ema_20": ema_20,
                "sl_mult": self.sl_mult,
                "tp_mult": self.tp_mult,
                "pretrade_profile": "london_gold_brk",
                "trailing_override": {
                    "mode": LONDON_GOLD_INTRADAY_MODE,
                    "max_hold_hours": self.max_hold_hours,
                    "friday_close_utc": self.friday_close_utc,
                    "skip_trade_plan": True,
                },
            },
        )
