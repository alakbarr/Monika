"""E5 FX Yield-Carry JPY D1 Trend Strategy across 7 JPY pairs using causal US10Y yields."""

from __future__ import annotations

from datetime import date, datetime, timezone
import logging
import math
from typing import Any, Optional

import numpy as np

from monika.application.analysis.strategies.base_strategy import EdgeSignal, EdgeStrategy
from monika.application.analysis.strategies.registry import StrategyRegistry
import monika.core.primitives.clock as clock
from monika.domain.market.instrument_identity import canonical_symbol
from monika.domain.ports.macro_data_port import get_macro_data_port

logger = logging.getLogger("TradingAgent.FxYieldCarryJpy")

JPY_CARRY_SYMBOLS: frozenset[str] = frozenset({"USDJPY", "EURJPY", "GBPJPY", "AUDJPY", "CADJPY", "CHFJPY", "NZDJPY"})


def _normalize_yield_date(raw_dt: Any) -> date | None:
    if isinstance(raw_dt, datetime):
        return raw_dt.date()
    if isinstance(raw_dt, date):
        return raw_dt
    if isinstance(raw_dt, str) and len(raw_dt) >= 10:
        try:
            return date.fromisoformat(raw_dt[:10])
        except ValueError:
            return None
    return None


@StrategyRegistry.register
class FxYieldCarryJpyStrategy(EdgeStrategy):
    """Causal D1 US10Y yield-slope + vol-adjusted momentum trend across 7 JPY crosses."""

    strategy_id: str = "fx_yield_carry_jpy"
    applicable_symbols: set[str] = set(JPY_CARRY_SYMBOLS)
    compatible_regimes: set[str] = {"ALL"}
    factor_family: str = "fx_carry_macro"
    entry_timeframe: str = "D1"
    min_sample_size: int = 30

    def __init__(self, settings: Optional[dict[str, Any]] = None, *args: Any, **kwargs: Any) -> None:
        super().__init__(settings or {}, *args, **kwargs)
        self.atr_sl_mult: float = float(self.cfg.get("atr_sl_mult", 2.0))
        self.atr_tp_mult: float = float(self.cfg.get("atr_tp_mult", 3.5))
        self.trail_mult: float = float(self.cfg.get("trail_mult", 2.2))
        self.max_hold_trading_days: int = int(self.cfg.get("max_hold_trading_days", 30))

    def is_enabled(self, symbol: str) -> bool:
        if "enabled" in self.cfg and not self.cfg.get("enabled", True):
            return False
        raw_syms = self.cfg.get("applicable_symbols")
        allowed = {canonical_symbol(str(s)) for s in raw_syms} if isinstance(raw_syms, list) else JPY_CARRY_SYMBOLS
        return canonical_symbol(symbol) in allowed

    @staticmethod
    def _invalid(symbol: str, reason: str) -> EdgeSignal:
        return EdgeSignal(
            strategy_id="fx_yield_carry_jpy",
            symbol=symbol,
            direction=None,
            valid=False,
            confidence=0.0,
            factor_family="fx_carry_macro",
            exit_style="d1_atr_trail",
            rationale=reason,
        )

    async def evaluate(
        self,
        session: Any,
        symbol: str,
        settings: Optional[dict[str, Any]] = None,
        as_of: Optional[datetime] = None,
    ) -> EdgeSignal:
        _ = settings
        if canonical_symbol(symbol) not in JPY_CARRY_SYMBOLS:
            return self._invalid(symbol, f"{symbol} is not in E5 JPY carry universe")

        now = as_of or clock.now()
        utc_now = now.replace(tzinfo=timezone.utc) if now.tzinfo is None else now.astimezone(timezone.utc)

        macro_port = get_macro_data_port(session)
        if macro_port is None:
            return self._invalid(symbol, "MacroDataPort unavailable for causal US10Y lookup")

        raw_yields = await macro_port.get_treasury_yields(tenor="10Y", limit=60, as_of=utc_now)
        seen_dates: dict[date, float] = {}
        for row in raw_yields or ():
            if not isinstance(row, dict):
                continue
            nd = _normalize_yield_date(row.get("date"))
            yv = row.get("yield_percent")
            if nd is None or nd in seen_dates or yv is None or isinstance(yv, bool):
                continue
            fv = float(yv)
            if math.isfinite(fv):
                seen_dates[nd] = fv

        if len(seen_dates) < 45:
            return self._invalid(symbol, f"Insufficient unique US10Y yield dates ({len(seen_dates)} < 45)")
        ordered_dates = sorted(seen_dates.keys())
        latest_date = ordered_dates[-1]
        age_days = (utc_now.date() - latest_date).days
        if age_days < 0 or age_days > 7:
            return self._invalid(symbol, f"Stale or future US10Y yield date {latest_date} (age={age_days}d)")
        us10y = np.array([seen_dates[d] for d in ordered_dates], dtype=float)
        y_chg = float(us10y[-1] - np.mean(us10y[-40:]))

        bars = await self.get_historical_candles(session, symbol, "D1", 80, as_of=utc_now, closed_only=True)
        if len(bars) < 65:
            return self._invalid(symbol, f"Insufficient closed D1 bars ({len(bars)} < 65)")

        closes = np.array([float(b.close) for b in bars], dtype=float)
        if not np.all(np.isfinite(closes[-61:])) or np.any(closes[-61:] <= 0.0):
            return self._invalid(symbol, "Non-positive or non-finite D1 close")

        rets = np.diff(closes[-61:]) / closes[-61:-1]
        vol60 = max(0.05, float(np.std(rets, ddof=1)) * math.sqrt(252.0))
        mom = float((closes[-1] / np.mean(closes[-60:]) - 1.0) / (vol60 / 2.0))

        if y_chg > 0.0 and mom > 0.20:
            direction = "buy"
        elif y_chg < 0.0 and mom < -0.20:
            direction = "sell"
        else:
            return self._invalid(symbol, f"No carry-momentum alignment (y_chg={y_chg:+.3f}, mom={mom:+.3f})")

        atr14 = EdgeStrategy.compute_atr(bars[-30:], period=14)
        if not math.isfinite(atr14) or atr14 <= 0.0:
            return self._invalid(symbol, "Zero or non-finite D1 ATR14")

        entry_px = round(float(closes[-1]), 3)
        sl_dist = self.atr_sl_mult * atr14
        tp_dist = self.atr_tp_mult * atr14
        if direction == "buy":
            sl = round(entry_px - sl_dist, 3)
            tp = round(entry_px + tp_dist, 3)
        else:
            sl = round(entry_px + sl_dist, 3)
            tp = round(max(0.001, entry_px - tp_dist), 3)

        return EdgeSignal(
            strategy_id=self.strategy_id,
            symbol=symbol,
            direction=direction,
            valid=True,
            confidence=0.68,
            entry_price=entry_px,
            stop_loss=sl,
            take_profit=tp,
            max_hold_minutes=self.max_hold_trading_days * 1440,
            ttl_minutes=120,
            factor_family=self.factor_family,
            exit_style="d1_atr_trail",
            rationale=f"E5 FX Yield Carry JPY {direction.upper()} (y_chg={y_chg:+.3f}, mom={mom:+.3f})",
            tags=["fx_carry", "d1_yield_carry"],
            meta={
                "pretrade_profile": "cta_d1_trend",
                "macro_gate_exempt": True,
                "ranking_score": round(abs(mom), 6),
                "atr": round(atr14, 5),
                "us10y_slope": round(y_chg, 4),
                "mom_score": round(mom, 4),
                "trailing_override": {
                    "mode": "d1_atr_trail",
                    "trail_mult": self.trail_mult,
                    "max_hold_trading_days": self.max_hold_trading_days,
                    "skip_trade_plan": True,
                    "exempt_friday_close": True,
                    "exempt_news_close": True,
                },
            },
        )


__all__ = ["FxYieldCarryJpyStrategy", "JPY_CARRY_SYMBOLS"]
