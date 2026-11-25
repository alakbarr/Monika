from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Optional


import monika.core.primitives.clock as clock
from monika.application.analysis.strategies.base_strategy import CandleDict, EdgeSignal, EdgeStrategy
from monika.application.analysis.strategies.pretrade_gate import DEFAULT_ROUND_TRIP_COSTS
from monika.application.analysis.strategies.registry import StrategyRegistry

logger = logging.getLogger("TradingAgent.AsiaBrkMetals")


@StrategyRegistry.register
class AsiaBrkMetalsStrategy(EdgeStrategy):
    """
    Asian Session Range (01:00-05:59 UTC) London Breakout for XAUUSD and XAGUSD.
    Trades 06:00-11:59 UTC aligned with D1 EMA20/EMA50 trend, H4 ATR SL = 1.5x,
    TP >= 1.5R + 1 tick, managed via M15 BE65 lock and 12h/Friday 20:30 UTC exit.
    """

    strategy_id: str = "asia_brk_metals"
    applicable_symbols: set[str] = {"XAUUSD", "XAGUSD"}
    compatible_regimes: set[str] = {"ALL"}
    factor_family: str = "breakout_metals"
    entry_timeframe: str = "H1"
    execution_timeframe: str = "M15"
    min_sample_size: int = 50

    def __init__(self, settings: Optional[dict[str, Any]] = None, *args: Any, **kwargs: Any) -> None:
        super().__init__(settings or {}, *args, **kwargs)
        self.be_trigger_r: float = float(self.cfg.get("be_trigger_r", 0.65))
        self.be_lock_r: float = float(self.cfg.get("be_lock_r", 0.15))
        self.max_hold_hours: float = float(self.cfg.get("max_hold_hours", 12.0))
        self.max_cost_to_sl_ratio: float = float(self.cfg.get("max_cost_to_sl_ratio", 0.15))

    def _effective_symbols(self) -> set[str]:
        cfg_syms = self.cfg.get("applicable_symbols")
        if isinstance(cfg_syms, (list, tuple, set)) and cfg_syms:
            return {str(s).strip().upper() for s in cfg_syms if s}
        return set(self.applicable_symbols)

    @staticmethod
    def _invalid(symbol: str, reason: str) -> EdgeSignal:
        return EdgeSignal(
            strategy_id="asia_brk_metals",
            symbol=symbol,
            direction=None,
            valid=False,
            confidence=0.0,
            factor_family="breakout_metals",
            exit_style="metals_m15_be65",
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
            return self._invalid(symbol, f"{symbol} not in metals Asia breakout universe")

        now = as_of or clock.now()
        utc_now = now.replace(tzinfo=timezone.utc) if now.tzinfo is None else now.astimezone(timezone.utc)

        # Breakout entry strictly 06:00 - 11:59 UTC (never enter during rollover)
        if not (6 <= utc_now.hour <= 11):
            return self._invalid(symbol, f"Outside 06:00-11:59 UTC breakout window ({utc_now.hour:02d}:00 UTC)")

        m15_bars = await self.get_historical_candles(session, sym_up, "M15", 80, as_of=utc_now, closed_only=True)
        h4_bars = await self.get_historical_candles(session, sym_up, "H4", 40, as_of=utc_now, closed_only=True)
        d1_bars = await self.get_historical_candles(session, sym_up, "D1", 65, as_of=utc_now, closed_only=True)

        # Exclude unclosed forming bars using broker-offset-agnostic closed-bar cutoffs
        cur_m15_cutoff = EdgeStrategy._closed_before_cutoff(utc_now, "M15", sym_up)
        closed_m15: list[CandleDict] = [
            b
            for b in m15_bars
            if ((bt := EdgeStrategy.parse_candle_utc(b.get("timestamp"))) is None or bt < cur_m15_cutoff)
        ]

        cur_d1_cutoff = EdgeStrategy._closed_before_cutoff(utc_now, "D1", sym_up)
        closed_d1 = [
            b
            for b in d1_bars
            if ((bt := EdgeStrategy.parse_candle_utc(b.get("timestamp"))) is None or bt < cur_d1_cutoff)
        ]
        cur_h4_cutoff = EdgeStrategy._closed_before_cutoff(utc_now, "H4", sym_up)
        closed_h4 = [
            b
            for b in h4_bars
            if ((bt := EdgeStrategy.parse_candle_utc(b.get("timestamp"))) is None or bt < cur_h4_cutoff)
        ]

        if len(closed_m15) < 20 or len(closed_h4) < 16 or len(closed_d1) < 52:
            return self._invalid(
                symbol,
                f"Insufficient closed bars (M15={len(closed_m15)}, H4={len(closed_h4)}, D1={len(closed_d1)})",
            )

        # Clean Asia range: 01:00 - 05:59 UTC of current UTC trading day
        asia_bars = []
        for b in closed_m15:
            bt = EdgeStrategy.parse_candle_utc(b.get("timestamp"))
            if bt and bt.date() == utc_now.date() and (1 <= bt.hour <= 5):
                asia_bars.append(b)
        if len(asia_bars) < 8:
            return self._invalid(symbol, f"Insufficient Asia range bars (found {len(asia_bars)})")

        asia_high = max(float(b.high) for b in asia_bars)
        asia_low = min(float(b.low) for b in asia_bars)
        asia_range = asia_high - asia_low

        h4_atr = EdgeStrategy.compute_atr(closed_h4[-25:], period=14)
        m15_atr = EdgeStrategy.compute_atr(closed_m15[-25:], period=14)
        if h4_atr <= 0.0 or m15_atr <= 0.0:
            return self._invalid(symbol, "Zero ATR on metals bars")

        if asia_range < 0.25 * h4_atr or asia_range > 2.8 * h4_atr:
            return self._invalid(symbol, f"Asia range {asia_range:.2f} out of calibrated band for H4 ATR {h4_atr:.2f}")

        # Latest closed M15 candle + rollover/gap check (>0.35 * M15 ATR14)
        sig_bar = closed_m15[-1]
        prev_bar = closed_m15[-2]
        sig_ts = EdgeStrategy.parse_candle_utc(sig_bar.get("timestamp"))
        if sig_ts is not None and sig_ts.hour in (21, 22, 23):
            return self._invalid(symbol, "Rollover bar skipped")
        gap = abs(float(sig_bar.open) - float(prev_bar.close))
        if gap > 0.35 * max(m15_atr, 1e-6):
            return self._invalid(symbol, f"Rollover/open gap {gap:.3f} > 0.35*M15_ATR")

        d1_closes = [float(b.close) for b in closed_d1]
        ema20 = EdgeStrategy.compute_ema(d1_closes, 20)
        ema50 = EdgeStrategy.compute_ema(d1_closes, 50)

        sig_close = float(sig_bar.close)
        prev_close = float(prev_bar.close)
        direction: Optional[str] = None
        if sig_close > asia_high and prev_close <= asia_high and ema20 > ema50:
            direction = "buy"
        elif sig_close < asia_low and prev_close >= asia_low and ema20 < ema50:
            direction = "sell"

        if direction is None:
            return self._invalid(symbol, f"No clean Asia breakout aligned with D1 EMA20/50 (close={sig_close:.2f})")

        eff_settings = settings if isinstance(settings, dict) else self.settings
        risk_cfg = eff_settings.get("trading", {}).get("risk", {}) if isinstance(eff_settings, dict) else {}
        min_rr = float(risk_cfg.get("min_rr_ratio", 1.5) if isinstance(risk_cfg, dict) else 1.5)

        tick_size = 0.001 if sym_up == "XAGUSD" else 0.01
        digits = 3 if sym_up == "XAGUSD" else 2
        sl_dist = 1.5 * h4_atr
        rt_cost = float(DEFAULT_ROUND_TRIP_COSTS.get(sym_up, 0.0))
        max_cost_ratio = float(self.cfg.get("max_cost_to_sl_ratio", self.max_cost_to_sl_ratio))
        if rt_cost > 0.0 and (rt_cost / sl_dist) > max_cost_ratio:
            return self._invalid(symbol, f"Friction/SL ratio {rt_cost / sl_dist:.2%} exceeds {max_cost_ratio:.0%}")
        tp_dist = max(1.5 * sl_dist, min_rr * sl_dist) + tick_size
        entry_px = round(sig_close, digits)
        if direction == "buy":
            sl = round(entry_px - sl_dist, digits)
            tp = round(entry_px + tp_dist, digits)
        else:
            sl = round(entry_px + sl_dist, digits)
            tp = round(entry_px - tp_dist, digits)

        if sl <= 0.0 or tp <= 0.0:
            return self._invalid(symbol, f"Degenerate SL/TP calculated (sl={sl}, tp={tp})")

        be_trigger_r = float(self.cfg.get("be_trigger_r", self.be_trigger_r))
        be_lock_r = float(self.cfg.get("be_lock_r", self.be_lock_r))
        max_hold_hours = float(self.cfg.get("max_hold_hours", self.max_hold_hours))

        return EdgeSignal(
            strategy_id=self.strategy_id,
            symbol=sym_up,
            direction=direction,
            valid=True,
            confidence=0.78,
            entry_price=entry_px,
            stop_loss=sl,
            take_profit=tp,
            max_hold_minutes=int(max_hold_hours * 60),
            ttl_minutes=30,
            factor_family=self.factor_family,
            exit_style="metals_m15_be65",
            rationale=(
                f"Asia Range [{asia_low:.{digits}f}, {asia_high:.{digits}f}] {direction.upper()} breakout "
                f"@ {entry_px:.{digits}f} aligned with D1 EMA20/50"
            ),
            tags=["breakout", "metals", "asia_london_breakout"],
            meta={
                "macro_gate_exempt": True,
                "pretrade_profile": "metals_m15_brk",
                "atr": round(h4_atr, 4),
                "trailing_override": {
                    "mode": "metals_m15_be65",
                    "be_trigger_r": be_trigger_r,
                    "be_lock_r": be_lock_r,
                    "max_hold_hours": max_hold_hours,
                    "friday_close_utc": "20:30",
                    "skip_trade_plan": True,
                },
            },
        )
