"""E8 Bearish Equity Opening Gap-Fade Short Strategy (US Equities 303, 09:30-09:38 ET, mandatory Track 1)."""

from __future__ import annotations

from datetime import datetime, timezone
import logging
import math
from typing import Any, Optional
from zoneinfo import ZoneInfo

import numpy as np

from monika.application.analysis.strategies.base_strategy import CandleDict, EdgeSignal, EdgeStrategy
from monika.application.analysis.strategies.connors_rsi2_equity import (
    _bar_et_date,
    _load_equity_universe_symbols,
    _resolve_live_open_quote,
)
from monika.application.analysis.strategies.registry import StrategyRegistry
import monika.core.primitives.clock as clock
from monika.core.validation.market_calendar import is_nyse_holiday
from monika.domain.execution.market_friction import default_friction_for_symbol
from monika.domain.market.instrument_identity import is_equity_cfd_symbol, strip_broker_affixes
from monika.domain.risk.position_sizing import get_instrument_spec

logger = logging.getLogger("TradingAgent.EquityGapFadeBearShort")
_NY_TZ = ZoneInfo("America/New_York")


@StrategyRegistry.register
class EquityGapFadeBearShortStrategy(EdgeStrategy):
    """Causal bearish-regime intraday gap-up fade short across 303 US Equity CFDs (mandatory Track 1 audit)."""

    strategy_id: str = "equity_gap_fade_bear_short"
    applicable_symbols: set[str] = _load_equity_universe_symbols()
    compatible_regimes: set[str] = {"ALL"}
    factor_family: str = "mean_reversion_equity_short"
    entry_timeframe: str = "D1"
    min_sample_size: int = 50

    def __init__(self, settings: Optional[dict[str, Any]] = None, *args: Any, **kwargs: Any) -> None:
        super().__init__(settings or {}, *args, **kwargs)
        self.atr_sl_mult: float = float(self.cfg.get("atr_sl_mult", 1.5))
        self.atr_tp_mult: float = float(self.cfg.get("atr_tp_mult", 2.25))
        self.min_open_gap_atr: float = float(self.cfg.get("min_open_gap_atr", 0.80))
        self.max_open_gap_atr: float = float(self.cfg.get("max_open_gap_atr", 2.20))
        self.max_spread_bps: float = float(self.cfg.get("max_spread_bps", 18.0))

    def is_enabled(self, symbol: str) -> bool:
        if "enabled" in self.cfg:
            if not self.cfg.get("enabled", True):
                return False
        elif isinstance(self.settings, dict) and self.settings.get("trading", {}).get("decision_mode") == "ai_only":
            return False
        return is_equity_cfd_symbol(symbol)

    @staticmethod
    def _invalid(symbol: str, reason: str) -> EdgeSignal:
        return EdgeSignal(
            strategy_id="equity_gap_fade_bear_short",
            symbol=symbol,
            direction=None,
            valid=False,
            confidence=0.0,
            factor_family="mean_reversion_equity_short",
            force_session_close=True,
            exit_style="equity_intraday_eod",
            rationale=reason,
        )

    async def evaluate(
        self,
        session: Any,
        symbol: str,
        settings: Optional[dict[str, Any]] = None,
        as_of: Optional[datetime] = None,
    ) -> EdgeSignal:
        if not is_equity_cfd_symbol(symbol):
            return self._invalid(symbol, f"{symbol} is not a US Equity CFD")

        eff_settings = settings if isinstance(settings, dict) else self.settings
        trading_cfg = eff_settings.get("trading", {}) if isinstance(eff_settings, dict) else {}
        explicit_qu = trading_cfg.get("quant_universe") if isinstance(trading_cfg, dict) else None
        if isinstance(explicit_qu, list) and explicit_qu:
            allowed_canons = {strip_broker_affixes(str(s)) for s in explicit_qu}
            if symbol.upper() not in {str(s).upper() for s in explicit_qu} and (
                strip_broker_affixes(symbol) not in allowed_canons
            ):
                return self._invalid(symbol, f"{symbol} outside configured quant_universe")

        now = as_of or clock.now()
        utc_now = now.replace(tzinfo=timezone.utc) if now.tzinfo is None else now.astimezone(timezone.utc)
        et_now = utc_now.astimezone(_NY_TZ)
        if et_now.weekday() >= 5 or is_nyse_holiday(et_now.date()):
            return self._invalid(symbol, f"NYSE closed on {et_now.date().isoformat()}")

        et_mins = et_now.hour * 60 + et_now.minute
        window_end_mins = (9 * 60 + 30) + int(self.cfg.get("nyse_entry_window_minutes", 8))
        if not ((9 * 60 + 30) <= et_mins <= window_end_mins):
            return self._invalid(symbol, f"Outside NYSE cash open 09:30-09:38 ET ({et_now.strftime('%H:%M')} ET)")

        eq_bars = await self.get_historical_candles(session, symbol, "D1", 220, as_of=utc_now, closed_only=False)
        today_bar: Optional[CandleDict] = None
        closed_eq: list[CandleDict] = []
        for b in eq_bars:
            bd = _bar_et_date(b)
            if bd is None or bd < et_now.date():
                closed_eq.append(b)
            elif bd == et_now.date():
                today_bar = b

        if len(closed_eq) < 202:
            return self._invalid(symbol, f"Insufficient closed D1 history ({len(closed_eq)} < 202)")

        closes = np.array([float(b.close) for b in closed_eq[-202:]], dtype=float)
        if not np.all(np.isfinite(closes)) or np.any(closes <= 0.0):
            return self._invalid(symbol, "Non-positive or non-finite equity close price")

        prev_close = float(closes[-1])
        sma200 = float(np.mean(closes[-200:]))
        min_price_usd = float(self.cfg.get("min_price_usd", 10.0))
        if prev_close < min_price_usd:
            return self._invalid(symbol, f"Stock close {prev_close:.2f} below min_price_usd {min_price_usd:.2f}")
        if prev_close >= sma200:
            return self._invalid(symbol, f"Stock close {prev_close:.2f} >= SMA200 {sma200:.2f} (not bearish)")

        atr14 = EdgeStrategy.compute_atr(closed_eq[-30:], period=14)
        if not math.isfinite(atr14) or atr14 <= 0.0:
            return self._invalid(symbol, "Zero or negative ATR14 on D1 bars")
        min_atr_pct = float(self.cfg.get("min_atr_pct", 0.025))
        if (atr14 / prev_close) < min_atr_pct:
            return self._invalid(symbol, f"ATR14/Close {atr14 / prev_close:.2%} below {min_atr_pct:.1%} floor")

        open_quote, spread, genuine_open = _resolve_live_open_quote(
            symbol,
            eff_settings=eff_settings,
            trading_cfg=trading_cfg,
            today_bar=today_bar,
            prev_close=prev_close,
            direction="sell",
            as_of=as_of,
        )
        if not genuine_open or not math.isfinite(open_quote) or open_quote < 5.0:
            return self._invalid(symbol, "Genuine live bid open quote >= $5.00 required (fail closed)")

        gap_atr = (open_quote - prev_close) / atr14
        if gap_atr < self.min_open_gap_atr or gap_atr > self.max_open_gap_atr:
            return self._invalid(
                symbol,
                f"Open gap {gap_atr:+.2f} ATR outside [{self.min_open_gap_atr:+.2f}, {self.max_open_gap_atr:+.2f}]",
            )

        max_spread_ratio = self.max_spread_bps / 10000.0
        if as_of is None:
            if spread <= 0.0 or (spread / open_quote) > max_spread_ratio:
                return self._invalid(
                    symbol, f"Live spread ratio {spread / open_quote:.4f} exceeds {max_spread_ratio:.4f}"
                )
        else:
            spec = get_instrument_spec(symbol)
            if spec is None or float(spec.pip_size) <= 0.0:
                return self._invalid(symbol, f"Instrument spec missing or invalid pip_size for {symbol}")
            fric = default_friction_for_symbol(symbol)
            spread_px = float(fric["spread_pips"]) * float(spec.pip_size)
            if spread_px / open_quote > max_spread_ratio:
                return self._invalid(
                    symbol, f"PIT spread ratio {spread_px / open_quote:.4f} exceeds {max_spread_ratio:.4f}"
                )

        entry_px = round(open_quote, 2)
        sl = round(entry_px + self.atr_sl_mult * atr14, 2)
        tp = round(max(0.01, entry_px - self.atr_tp_mult * atr14), 2)
        if sl <= entry_px or tp >= entry_px:
            return self._invalid(symbol, f"Invalid short SL/TP geometry entry={entry_px} sl={sl} tp={tp}")

        return EdgeSignal(
            strategy_id=self.strategy_id,
            symbol=symbol,
            direction="sell",
            valid=True,
            confidence=0.72,
            entry_price=entry_px,
            stop_loss=sl,
            take_profit=tp,
            max_hold_minutes=420,
            ttl_minutes=60,
            factor_family=self.factor_family,
            force_session_close=True,
            exit_style="equity_intraday_eod",
            rationale=(
                f"E8 Bear Gap Fade Short {gap_atr:+.2f} ATR (Close {prev_close:.2f}<SMA200 {sma200:.2f}, EOD 15:55 ET)"
            ),
            tags=["equity_cfd", "intraday_gap_fade_short"],
            meta={
                "pretrade_profile": "equity_intraday_gap",
                "macro_gate_exempt": True,
                "slot_decay_eligible": True,
                "ranking_score": round(gap_atr, 6),
                "atr": round(atr14, 4),
                "gap_atr": round(gap_atr, 3),
                "trailing_override": {
                    "mode": "equity_intraday_eod",
                    "eod_close_et_hour": 15,
                    "eod_close_et_minute": 55,
                    "max_hold_hours": 7.0,
                    "skip_trade_plan": True,
                    "exempt_friday_close": True,
                    "exempt_usd_news_close": True,
                },
            },
        )


__all__ = ["EquityGapFadeBearShortStrategy"]
