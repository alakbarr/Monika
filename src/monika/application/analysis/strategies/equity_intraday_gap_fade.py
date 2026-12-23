from __future__ import annotations

from datetime import datetime, timezone
import logging
import math
from typing import Any, Optional
from zoneinfo import ZoneInfo

import numpy as np

from monika.application.analysis.calculators.macro_regime_grounding import evaluate_macro_intermarket_gate
from monika.application.analysis.strategies.base_strategy import CandleDict, EdgeSignal, EdgeStrategy
from monika.application.analysis.strategies.connors_rsi2_equity import (
    _bar_et_date,
    _load_equity_universe_symbols,
    _resolve_live_open_quote,
)
from monika.application.analysis.strategies.registry import StrategyRegistry
from monika.application.validation.data_validator import _is_nyse_holiday
import monika.core.primitives.clock as clock
from monika.domain.market.instrument_identity import is_equity_cfd_symbol, strip_broker_affixes
from monika.domain.ports.macro_data_port import get_macro_data_port

logger = logging.getLogger("TradingAgent.EquityIntradayGapFade")
_NY_TZ = ZoneInfo("America/New_York")


@StrategyRegistry.register
class EquityIntradayGapFadeStrategy(EdgeStrategy):
    """
    S5 Intraday Equity Opening Gap Fade Strategy across 303 US Equity CFDs (Zero Overnight Swap).
    Evaluated strictly at NYSE Cash Open (09:30-09:40 ET). Causal gates:
    US500 > SMA200 & SMA50, SPX_Gap < 0.15 ATR, VIX <= 33, NO EQ_EARN +-24h,
    Stock > SMA150, Price >= $10, ATR% >= 2.5%, RVOL >= 1.0, Gap in [-2.2, -0.80] ATR,
    SL = 1.5*ATR14, TP = 2.25*ATR14 (1.50 R:R), forced same-day exit at 15:55 ET.
    """

    strategy_id: str = "equity_intraday_gap_fade"
    applicable_symbols: set[str] = _load_equity_universe_symbols()
    compatible_regimes: set[str] = {"ALL"}
    factor_family: str = "mean_reversion_equity"
    entry_timeframe: str = "D1"
    min_sample_size: int = 50

    def __init__(self, settings: Optional[dict[str, Any]] = None, *args: Any, **kwargs: Any) -> None:
        super().__init__(settings or {}, *args, **kwargs)
        self.atr_sl_mult: float = float(self.cfg.get("atr_sl_mult", 1.6))
        self.atr_tp_mult: float = float(self.cfg.get("atr_tp_mult", 2.4))
        self.min_open_gap_atr: float = float(self.cfg.get("min_open_gap_atr", -2.00))
        self.max_open_gap_atr: float = float(self.cfg.get("max_open_gap_atr", -0.75))
        self.min_rvol: float = float(self.cfg.get("min_rvol", 1.0))
        self.max_vol_shock: float = float(self.cfg.get("max_vol_shock", 1.70))
        self.require_close_above_sma50: bool = bool(self.cfg.get("require_close_above_sma50", False))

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
            strategy_id="equity_intraday_gap_fade",
            symbol=symbol,
            direction=None,
            valid=False,
            confidence=0.0,
            factor_family="mean_reversion_equity",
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
        risk_cfg = trading_cfg.get("risk", {}) if isinstance(trading_cfg, dict) else {}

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

        if et_now.weekday() >= 5 or _is_nyse_holiday(et_now.date()):
            return self._invalid(symbol, f"NYSE closed on {et_now.date().isoformat()}")

        et_mins = et_now.hour * 60 + et_now.minute
        window_end_mins = int(self.cfg.get("nyse_entry_window_minutes", 10)) + (9 * 60 + 30)
        if not ((9 * 60 + 30) <= et_mins <= window_end_mins):
            return self._invalid(symbol, f"Outside NYSE cash open 09:30-09:40 ET ({et_now.strftime('%H:%M')} ET)")

        # Fetch up to as_of (closed_only=False) so today's forming D1 open is visible via today_bar.open;
        # _bar_et_date() below strictly isolates prior closed D1 bars (< et_now.date()) for all indicators.
        eq_bars = await self.get_historical_candles(session, symbol, "D1", 170, as_of=utc_now, closed_only=False)
        spx_bars = await self.get_historical_candles(session, "US500", "D1", 225, as_of=utc_now, closed_only=False)

        today_bar: Optional[CandleDict] = None
        closed_eq: list[CandleDict] = []
        for b in eq_bars:
            bd = _bar_et_date(b)
            if bd is None or bd < et_now.date():
                closed_eq.append(b)
            elif bd == et_now.date():
                today_bar = b

        spx_today_bar: Optional[CandleDict] = None
        closed_spx: list[CandleDict] = []
        for b in spx_bars:
            sbd = _bar_et_date(b)
            if sbd is None or sbd < et_now.date():
                closed_spx.append(b)
            elif sbd == et_now.date():
                spx_today_bar = b

        if len(closed_eq) < 152 or len(closed_spx) < 215:
            return self._invalid(
                symbol, f"Insufficient closed D1 history (eq={len(closed_eq)} < 152, spx={len(closed_spx)} < 215)"
            )

        spx_closes = np.array([float(b.close) for b in closed_spx[-215:]], dtype=float)
        if not np.all(np.isfinite(spx_closes)) or np.any(spx_closes <= 0.0):
            return self._invalid(symbol, "Non-positive or non-finite US500 close price")
        spx_close_last = float(spx_closes[-1])
        spx_sma50 = float(np.mean(spx_closes[-50:]))
        spx_sma200 = float(np.mean(spx_closes[-200:]))

        spx_max_open_gap = float(self.cfg.get("spx_max_open_gap_atr", 0.15))
        spx_atr14 = EdgeStrategy.compute_atr(closed_spx[-30:], period=14)
        spx_open, _, spx_genuine = _resolve_live_open_quote(
            "US500",
            eff_settings=eff_settings,
            trading_cfg=trading_cfg,
            today_bar=spx_today_bar,
            prev_close=spx_close_last,
        )
        if not spx_genuine or spx_atr14 <= 0.0:
            return self._invalid(symbol, "US500 open gap filter requires genuine US500 open quote (fail closed)")
        spx_gap_atr = (spx_open - spx_close_last) / spx_atr14
        if spx_gap_atr >= spx_max_open_gap:
            return self._invalid(symbol, f"US500 open gap {spx_gap_atr:+.2f} ATR >= {spx_max_open_gap:+.2f} ATR")

        eq_closes = np.array([float(b.close) for b in closed_eq], dtype=float)
        if not np.all(np.isfinite(eq_closes[-150:])) or np.any(eq_closes[-150:] <= 0.0):
            return self._invalid(symbol, "Non-positive or non-finite equity close price")
        recent_rets = np.abs(np.diff(eq_closes[-6:]) / eq_closes[-6:-1])
        if len(recent_rets) > 0 and float(np.max(recent_rets)) > 0.35:
            return self._invalid(symbol, f"Split/anomaly D1 move >35% detected ({float(np.max(recent_rets)):.2%})")

        sma150 = float(np.mean(eq_closes[-150:]))
        prev_close = float(eq_closes[-1])
        min_price_usd = float(self.cfg.get("min_price_usd", 10.0))
        if prev_close < min_price_usd:
            return self._invalid(symbol, f"Stock close {prev_close:.2f} below min_price_usd {min_price_usd:.2f}")
        if prev_close <= sma150:
            return self._invalid(symbol, f"Stock close {prev_close:.2f} <= SMA150 {sma150:.2f}")
        if self.require_close_above_sma50:
            sma50 = float(np.mean(eq_closes[-50:]))
            if prev_close <= sma50:
                return self._invalid(symbol, f"Stock close {prev_close:.2f} <= SMA50 {sma50:.2f}")

        atr14 = EdgeStrategy.compute_atr(closed_eq[-30:], period=14)
        if not math.isfinite(atr14) or atr14 <= 0.0:
            return self._invalid(symbol, "Zero or negative ATR14 on D1 bars")
        atr_pct = atr14 / prev_close
        min_atr_pct = float(self.cfg.get("min_atr_pct", 0.025))
        max_atr_pct = float(self.cfg.get("max_atr_pct", 0.12))
        if atr_pct < min_atr_pct:
            return self._invalid(symbol, f"ATR14/Close {atr_pct:.2%} below {min_atr_pct:.1%} floor")
        if atr_pct > max_atr_pct:
            return self._invalid(symbol, f"ATR14/Close {atr_pct:.2%} exceeds {max_atr_pct:.0%} cap")

        high5 = max(float(b.high) for b in closed_eq[-5:])
        low5 = min(float(b.low) for b in closed_eq[-5:])
        vol_shock = (high5 - low5) / (atr14 * math.sqrt(5.0) * 1.9)
        if not math.isfinite(vol_shock) or vol_shock > self.max_vol_shock:
            return self._invalid(symbol, f"5D vol_shock {vol_shock:.2f} > max {self.max_vol_shock:.2f}")

        vols = [float(b.get("volume") or 0.0) for b in closed_eq[-21:]]
        if len(vols) < 21 or any(v < 0.0 or not math.isfinite(v) for v in vols):
            return self._invalid(symbol, "Insufficient volume history for RVOL calculation")
        avg_vol_20 = sum(vols[:-1]) / 20.0
        if avg_vol_20 <= 0.0:
            return self._invalid(symbol, "Zero 20D baseline volume for RVOL (fail closed)")
        rvol = vols[-1] / avg_vol_20
        min_rvol = float(self.cfg.get("min_rvol", self.min_rvol))
        if rvol < min_rvol:
            return self._invalid(symbol, f"RVOL {rvol:.2f} < min_rvol {min_rvol:.2f}")

        open_quote, spread, genuine_open = _resolve_live_open_quote(
            symbol,
            eff_settings=eff_settings,
            trading_cfg=trading_cfg,
            today_bar=today_bar,
            prev_close=prev_close,
            assumed_spread_usd=float(self.cfg.get("assumed_spread_usd", 0.0)),
        )
        if not genuine_open:
            return self._invalid(symbol, "Open-gap filter requires a genuine open quote (fail closed)")

        gap_atr = (open_quote - prev_close) / atr14
        min_gap = float(self.cfg.get("min_open_gap_atr", self.min_open_gap_atr))
        max_gap = float(self.cfg.get("max_open_gap_atr", self.max_open_gap_atr))
        if gap_atr < min_gap or gap_atr > max_gap:
            return self._invalid(symbol, f"Open gap {gap_atr:+.2f} ATR outside [{min_gap:+.2f}, {max_gap:+.2f}] ATR")

        atr_sl_mult = float(self.cfg.get("atr_sl_mult", self.atr_sl_mult))
        atr_tp_mult = float(self.cfg.get("atr_tp_mult", self.atr_tp_mult))
        min_rr = float(risk_cfg.get("min_rr_ratio", 1.5) if isinstance(risk_cfg, dict) else 1.5)

        sl_dist = max(0.05, atr_sl_mult * atr14)
        if spread > 0.0 and (spread / sl_dist) > 0.20:
            return self._invalid(symbol, f"Spread friction {spread / sl_dist:.1%} exceeds 20% floor")

        gate_ok, gate_reason, gate_telemetry = await evaluate_macro_intermarket_gate(
            symbol=symbol,
            strategy_id=self.strategy_id,
            as_of=utc_now,
            macro_data=get_macro_data_port(session),
            vix_max=float(self.cfg.get("vix_max", 33.0)),
            spx_close=spx_close_last,
            spx_sma50=spx_sma50,
            spx_sma200=spx_sma200,
            require_spx_above_sma50=True,
            require_spx_above_sma200=True,
            check_earnings_blackout=True,
            check_tier1_macro_blackout=True,
            fail_closed_on_missing_port=bool(self.cfg.get("require_macro_intermarket_gate", True)),
        )
        if not gate_ok:
            return self._invalid(symbol, f"Macro intermarket gate blocked: {gate_reason}")

        entry_px = round(open_quote, 2)
        sl = round(entry_px - sl_dist, 2)
        if sl <= 0.0 or entry_px <= sl:
            return self._invalid(symbol, f"Non-positive or degenerate SL ({sl}) at entry {entry_px}")

        actual_risk = entry_px - sl
        tp_dist = max(atr_tp_mult * atr14, actual_risk * min_rr + 0.01)
        tp = round(entry_px + tp_dist, 2)

        return EdgeSignal(
            strategy_id=self.strategy_id,
            symbol=symbol,
            direction="buy",
            valid=True,
            confidence=0.78,
            entry_price=entry_px,
            stop_loss=sl,
            take_profit=tp,
            max_hold_minutes=420,
            ttl_minutes=60,
            factor_family=self.factor_family,
            force_session_close=True,
            exit_style="equity_intraday_eod",
            rationale=(
                f"S5 Intraday Gap Fade {gap_atr:+.2f} ATR (RVOL={rvol:.2f}, "
                f"Close {prev_close:.2f}>SMA150 {sma150:.2f}, EOD 15:55 ET)"
            ),
            tags=["mean_reversion", "equity_cfd", "intraday_gap_fade"],
            meta={
                "slot_decay_eligible": True,
                "trend_aligned_pullback": True,
                "macro_gate_exempt": True,
                "intermarket_macro_gate_passed": True,
                "macro_gate_telemetry": gate_telemetry,
                "pretrade_profile": "equity_intraday_gap",
                "regime": "bull_gap_fade",
                "atr": round(atr14, 4),
                "vol_shock": round(vol_shock, 4),
                "gap_atr": round(gap_atr, 3),
                "rvol": round(rvol, 3),
                "ranking_score": round(abs(gap_atr) * min(3.0, rvol), 6),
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
