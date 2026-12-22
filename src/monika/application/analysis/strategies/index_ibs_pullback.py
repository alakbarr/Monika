from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal, ROUND_CEILING
import logging
import math
from typing import Any, Optional
from zoneinfo import ZoneInfo

import numpy as np

from monika.application.analysis.calculators.macro_regime_grounding import evaluate_macro_intermarket_gate
from monika.application.analysis.strategies.base_strategy import CandleDict, EdgeSignal, EdgeStrategy
from monika.application.analysis.strategies.connors_rsi2_equity import _bar_et_date
from monika.application.analysis.strategies.registry import StrategyRegistry
from monika.application.validation.data_validator import _is_nyse_holiday
import monika.core.primitives.clock as clock
from monika.domain.market.instrument_identity import resolve_instrument_identity
from monika.domain.ports.macro_data_port import get_macro_data_port

logger = logging.getLogger("TradingAgent.IndexIbsPullback")
_NY_TZ = ZoneInfo("America/New_York")


@StrategyRegistry.register
class IndexIbsPullbackStrategy(EdgeStrategy):
    """
    S2 US Index D1 Internal Bar Strength (IBS <= 0.20) Pullback Strategy on US100, US500 & US30.
    Causal rules: Close > SMA(200), down day (Close < PrevClose), IBS <= 0.20, RSI(2) <= 20,
    OpenGap <= 0.50 ATR, VIX(D-1) <= 33, evaluated at NYSE Cash Open (09:30-09:40 ET),
    SL = 3.0*ATR14, TP = 4.5*ATR14 (tp_rr_mult=1.50), managed via D1 SMA(5) / max 7 trading days exit.
    """

    strategy_id: str = "index_ibs_pullback"
    applicable_symbols: set[str] = {"US100", "US500", "US30"}
    compatible_regimes: set[str] = {"ALL"}
    factor_family: str = "mean_reversion_index"
    entry_timeframe: str = "D1"
    min_sample_size: int = 30

    def __init__(self, settings: Optional[dict[str, Any]] = None, *args: Any, **kwargs: Any) -> None:
        super().__init__(settings or {}, *args, **kwargs)
        self.ibs_max: float = float(self.cfg.get("ibs_max", 0.20))
        self.sl_atr_mult: float = float(self.cfg.get("sl_atr_mult", 3.0))
        self.tp_rr_mult: float = float(self.cfg.get("tp_rr_mult", 1.5))
        self.max_hold_trading_days: int = int(self.cfg.get("max_hold_trading_days", 7))

    def _effective_symbols(self) -> set[str]:
        cfg_syms = self.cfg.get("applicable_symbols")
        if isinstance(cfg_syms, (list, tuple, set)) and cfg_syms:
            return {str(s).strip().upper() for s in cfg_syms if s}
        return set(self.applicable_symbols)

    @staticmethod
    def _invalid(symbol: str, reason: str) -> EdgeSignal:
        return EdgeSignal(
            strategy_id="index_ibs_pullback",
            symbol=symbol,
            direction=None,
            valid=False,
            confidence=0.0,
            factor_family="mean_reversion_index",
            exit_style="equity_sma5_d1",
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
            return self._invalid(symbol, f"{symbol} not in index IBS pullback universe")

        now = as_of or clock.now()
        utc_now = now.replace(tzinfo=timezone.utc) if now.tzinfo is None else now.astimezone(timezone.utc)
        et_now = utc_now.astimezone(_NY_TZ)

        if et_now.weekday() >= 5 or _is_nyse_holiday(et_now.date()):
            return self._invalid(symbol, f"NYSE closed on {et_now.date().isoformat()}")

        et_mins = et_now.hour * 60 + et_now.minute
        window_end_mins = int(self.cfg.get("nyse_entry_window_minutes", 10)) + (9 * 60 + 30)
        if not ((9 * 60 + 30) <= et_mins <= window_end_mins):
            return self._invalid(symbol, f"Outside NYSE cash open 09:30-09:40 ET ({et_now.strftime('%H:%M')} ET)")

        # Fetch up to as_of (closed_only=False) so today's forming D1 open is visible via today_bar.open;
        # _bar_et_date() below strictly isolates prior closed D1 bars (< et_now.date()) for all indicators.
        d1_bars = await self.get_historical_candles(session, sym_up, "D1", 220, as_of=utc_now, closed_only=False)
        today_bar: Optional[CandleDict] = None
        closed_d1: list[CandleDict] = []
        for b in d1_bars:
            bd = _bar_et_date(b)
            if bd is None or bd < et_now.date():
                closed_d1.append(b)
            elif bd == et_now.date():
                today_bar = b

        if len(closed_d1) < 202:
            return self._invalid(symbol, f"Insufficient closed D1 history ({len(closed_d1)} < 202)")

        closes = np.array([float(b.close) for b in closed_d1[-202:]], dtype=float)
        if not (np.all(np.isfinite(closes)) and np.all(closes > 0.0)):
            return self._invalid(symbol, "Non-finite or non-positive index D1 close price")

        prev_bar = closed_d1[-1]
        prev_high = float(prev_bar.high)
        prev_low = float(prev_bar.low)
        prev_close = float(closes[-1])
        prev2_close = float(closes[-2])
        if not (math.isfinite(prev_high) and math.isfinite(prev_low) and prev_high > prev_low):
            return self._invalid(symbol, "Zero or invalid prior D1 bar range")

        sma200 = float(np.mean(closes[-200:]))
        if prev_close <= sma200:
            return self._invalid(symbol, f"Index close {prev_close:.2f} <= SMA200 {sma200:.2f}")

        if prev_close >= prev2_close:
            return self._invalid(symbol, "Prior D1 bar was not a down day")

        ibs = (prev_close - prev_low) / (prev_high - prev_low)
        ibs_max = float(self.cfg.get("ibs_max", self.ibs_max))
        if ibs > ibs_max:
            return self._invalid(symbol, f"IBS={ibs:.3f} > threshold {ibs_max:.2f}")
        rsi2_max = self.cfg.get("rsi2_max", 20.0)
        if rsi2_max is not None:
            rsi2 = self.compute_rsi(closes[-60:], period=2, method="wilder", min_bars=4)
            if not math.isfinite(rsi2) or rsi2 > float(rsi2_max):
                return self._invalid(symbol, f"Index RSI(2)={rsi2:.1f} invalid or > threshold {float(rsi2_max):.0f}")

        atr14 = EdgeStrategy.compute_atr(closed_d1[-30:], period=14)
        if not math.isfinite(atr14) or atr14 <= 0.0:
            return self._invalid(symbol, "Zero or non-finite D1 ATR14")

        genuine_open = today_bar is not None and float(today_bar.open) > 0.0
        open_quote = float(today_bar.open) if (today_bar is not None and genuine_open) else prev_close
        if abs(open_quote - prev_close) > 1.5 * atr14:
            return self._invalid(symbol, f"Opening gap {abs(open_quote - prev_close):.2f} > 1.5*ATR14")
        max_open_gap_atr = self.cfg.get("max_open_gap_atr", 0.50)
        if max_open_gap_atr is not None:
            if not genuine_open:
                return self._invalid(symbol, "Open-gap filter requires a genuine open quote (fail closed)")
            gap_atr = (open_quote - prev_close) / atr14
            if gap_atr > float(max_open_gap_atr):
                return self._invalid(symbol, f"Open gap {gap_atr:+.2f} ATR > max {float(max_open_gap_atr):+.2f} ATR")

        vix_max = self.cfg.get("vix_max", 33.0)
        gate_ok, gate_reason, gate_telemetry = await evaluate_macro_intermarket_gate(
            symbol=sym_up,
            strategy_id=self.strategy_id,
            as_of=utc_now,
            macro_data=get_macro_data_port(session),
            vix_max=float(vix_max) if vix_max is not None else None,
            check_tier1_macro_blackout=True,
            fail_closed_on_missing_port=bool(self.cfg.get("require_macro_intermarket_gate", True)),
        )
        if not gate_ok:
            return self._invalid(symbol, f"Macro intermarket gate blocked: {gate_reason}")

        sl_atr_mult = float(self.cfg.get("sl_atr_mult", self.sl_atr_mult))
        tp_rr_mult = float(self.cfg.get("tp_rr_mult", self.tp_rr_mult))
        ident = resolve_instrument_identity(sym_up)
        entry_px = round(open_quote, int(ident.digits))
        try:
            sl, tp = EdgeStrategy.build_bracket(
                entry_price=entry_px,
                direction="buy",
                atr=atr14,
                atr_multiplier_sl=sl_atr_mult,
                risk_reward_ratio=tp_rr_mult,
                symbol=sym_up,
            )
        except ValueError as err:
            return self._invalid(symbol, f"Degenerate bracket: {err}")

        # Guarantee post-rounding Decimal R:R >= tp_rr_mult by quantizing BUY TP away from entry (ceil)
        d_ent = Decimal(str(entry_px))
        d_sl = Decimal(str(sl))
        d_step = Decimal(f"1e-{int(ident.digits)}") if int(ident.digits) > 0 else Decimal("1")
        min_tp_dec = d_ent + (d_ent - d_sl) * Decimal(str(tp_rr_mult))
        tp_quant = (min_tp_dec / d_step).to_integral_value(rounding=ROUND_CEILING) * d_step
        if Decimal(str(tp)) < tp_quant:
            tp = float(tp_quant)

        hold_days = max(1, int(self.cfg.get("max_hold_trading_days", self.max_hold_trading_days)))
        confidence = round(min(0.92, 0.74 + max(0.0, (ibs_max - ibs) / max(ibs_max, 0.05)) * 0.16), 4)

        return EdgeSignal(
            strategy_id=self.strategy_id,
            symbol=sym_up,
            direction="buy",
            valid=True,
            confidence=confidence,
            entry_price=entry_px,
            stop_loss=sl,
            take_profit=tp,
            max_hold_minutes=hold_days * 1440,
            ttl_minutes=60,
            factor_family=self.factor_family,
            exit_style="equity_sma5_d1",
            rationale=(
                f"S2 Index D1 IBS={ibs:.3f}<={ibs_max:.2f} down-day pullback (Close {prev_close:.2f}>SMA200 {sma200:.2f})"
            ),
            tags=["mean_reversion", "indices", "d1_ibs"],
            meta={
                "slot_decay_eligible": True,
                "macro_gate_exempt": True,
                "intermarket_macro_gate_passed": True,
                "macro_gate_telemetry": gate_telemetry,
                "pretrade_profile": "index_d1_ibs",
                "regime": "index_ibs_pullback",
                "atr": round(atr14, 4),
                "ibs": round(ibs, 4),
                "ranking_score": round(1.0 - ibs, 6),
                "trailing_override": {
                    "mode": "equity_sma5_d1",
                    "max_hold_trading_days": hold_days,
                    "skip_trade_plan": True,
                    "exempt_friday_close": True,
                    "exempt_usd_news_close": True,
                },
            },
        )
