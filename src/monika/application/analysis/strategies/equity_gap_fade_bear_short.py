"""E8 Bearish Equity 3-5D SMA5 Swing Short Strategy (US Equities 303, 09:30-09:38 ET, mandatory Track 1)."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timezone
import logging
import math
from typing import Any, Optional
from zoneinfo import ZoneInfo

import numpy as np

from monika.application.analysis.calculators.macro_regime_grounding import _extract_finite_series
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
from monika.domain.ports.macro_data_port import get_macro_data_port
from monika.domain.risk.position_sizing import get_instrument_spec

logger = logging.getLogger("TradingAgent.EquityGapFadeBearShort")
_NY_TZ = ZoneInfo("America/New_York")


def _compute_vol_shock_5d(closed_bars: list[CandleDict], atr14: float) -> float:
    high5 = max(float(b.high) for b in closed_bars[-5:])
    low5 = min(float(b.low) for b in closed_bars[-5:])
    return (high5 - low5) / (atr14 * math.sqrt(5.0) * 1.9)


async def _load_vix_1d_chg(session: Any, utc_now: datetime) -> tuple[bool, float, str]:
    macro_port = get_macro_data_port(session)
    if macro_port is None:
        return False, 0.0, "MacroDataPort unavailable for VIX 1d change check (fail-closed)"
    try:
        rows = await macro_port.get_vix_series(limit=5, as_of=utc_now)
    except AttributeError:
        return False, 0.0, "VIX series unavailable on MacroDataPort (fail-closed)"
    vals = _extract_finite_series(rows)
    if len(vals) < 2:
        return False, 0.0, f"Insufficient VIX observations for 1d change ({len(vals)} < 2)"
    return True, (vals[0] / vals[1]) - 1.0, "ok"


@StrategyRegistry.register
class EquityGapFadeBearShortStrategy(EdgeStrategy):
    """Causal bearish-regime 3-5D SMA5 gap-up fade swing short across 303 US Equity CFDs (mandatory Track 1)."""

    strategy_id: str = "equity_gap_fade_bear_short"
    applicable_symbols: set[str] = _load_equity_universe_symbols()
    compatible_regimes: set[str] = {"ALL"}
    factor_family: str = "mean_reversion_equity_short"
    entry_timeframe: str = "D1"
    min_sample_size: int = 50

    def __init__(self, settings: Optional[dict[str, Any]] = None, *args: Any, **kwargs: Any) -> None:
        super().__init__(settings or {}, *args, **kwargs)
        self.atr_sl_mult: float = float(self.cfg.get("atr_sl_mult", 2.5))
        self.atr_tp_mult: float = float(self.cfg.get("atr_tp_mult", 4.0))
        self.min_open_gap_atr: float = float(self.cfg.get("min_open_gap_atr", 0.80))
        self.max_open_gap_atr: float = float(self.cfg.get("max_open_gap_atr", 1.75))
        self.max_spread_bps: float = float(self.cfg.get("max_spread_bps", 18.0))
        self.max_vol_shock: float = float(self.cfg.get("max_vol_shock", 1.50))
        self.spx_max_open_gap_atr: float = float(self.cfg.get("spx_max_open_gap_atr", 0.15))
        self.min_vix_1d_chg: float = float(self.cfg.get("min_vix_1d_chg", -0.06))
        self.max_hold_trading_days: int = int(self.cfg.get("max_hold_trading_days", 5))
        self.require_macro_filter: bool = bool(self.cfg.get("require_macro_filter", True))
        self.require_spx_below_sma200: bool = bool(self.cfg.get("require_spx_below_sma200", False))
        self.exit_style_mode: str = str(self.cfg.get("exit_style", "equity_sma5_d1") or "equity_sma5_d1")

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
            force_session_close=False,
            exit_style="equity_sma5_d1",
            rationale=reason,
        )

    async def _check_spx_open_gap(
        self,
        session: Any,
        *,
        utc_now: datetime,
        et_date: Any,
        eff_settings: Mapping[str, Any] | dict[str, Any],
        trading_cfg: Mapping[str, Any] | dict[str, Any],
    ) -> tuple[bool, float, str]:
        fetch_n = 225 if self.require_spx_below_sma200 else 35
        spx_bars = await self.get_historical_candles(session, "US500", "D1", fetch_n, as_of=utc_now, closed_only=False)
        spx_today: Optional[CandleDict] = None
        closed_spx: list[CandleDict] = []
        for b in spx_bars or ():
            sbd = _bar_et_date(b)
            if sbd is None or sbd < et_date:
                closed_spx.append(b)
            elif sbd == et_date:
                spx_today = b
        min_spx = 200 if self.require_spx_below_sma200 else 16
        if len(closed_spx) < min_spx:
            return False, 0.0, f"Insufficient US500 closed D1 history ({len(closed_spx)} < {min_spx})"
        spx_close = float(closed_spx[-1].close)
        if self.require_spx_below_sma200:
            spx_sma200 = float(np.mean([float(b.close) for b in closed_spx[-200:]]))
            if not math.isfinite(spx_sma200) or spx_close >= spx_sma200:
                return False, 0.0, f"US500 {spx_close:.2f} >= SMA200 {spx_sma200:.2f} (not bear regime)"
        spx_atr14 = EdgeStrategy.compute_atr(closed_spx[-30:], period=14)
        if not math.isfinite(spx_close) or spx_close <= 0.0 or not math.isfinite(spx_atr14) or spx_atr14 <= 0.0:
            return False, 0.0, "Invalid US500 close or ATR14 (fail-closed)"
        spx_open, _, spx_genuine = _resolve_live_open_quote(
            "US500",
            eff_settings=dict(eff_settings),
            trading_cfg=dict(trading_cfg),
            today_bar=spx_today,
            prev_close=spx_close,
        )
        if not spx_genuine or not math.isfinite(spx_open):
            return False, 0.0, "US500 open gap filter requires genuine open quote (fail-closed)"
        spx_gap_atr = (spx_open - spx_close) / spx_atr14
        if spx_gap_atr > self.spx_max_open_gap_atr:
            return False, spx_gap_atr, f"US500 open gap {spx_gap_atr:+.2f} ATR > {self.spx_max_open_gap_atr:+.2f} ATR"
        return True, spx_gap_atr, "ok"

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
        sma50 = float(np.mean(closes[-50:]))
        sma200 = float(np.mean(closes[-200:]))
        min_price_usd = float(self.cfg.get("min_price_usd", 10.0))
        if prev_close < min_price_usd:
            return self._invalid(symbol, f"Stock close {prev_close:.2f} below min_price_usd {min_price_usd:.2f}")
        if prev_close >= sma50 or prev_close >= sma200:
            return self._invalid(
                symbol,
                f"Stock close {prev_close:.2f} not below SMA50 ({sma50:.2f}) and SMA200 ({sma200:.2f})",
            )

        atr14 = EdgeStrategy.compute_atr(closed_eq[-30:], period=14)
        if not math.isfinite(atr14) or atr14 <= 0.0:
            return self._invalid(symbol, "Zero or negative ATR14 on D1 bars")
        min_atr_pct = float(self.cfg.get("min_atr_pct", 0.025))
        if (atr14 / prev_close) < min_atr_pct:
            return self._invalid(symbol, f"ATR14/Close {atr14 / prev_close:.2%} below {min_atr_pct:.1%} floor")

        vol_shock = _compute_vol_shock_5d(closed_eq, atr14)
        if not math.isfinite(vol_shock) or vol_shock > self.max_vol_shock:
            return self._invalid(symbol, f"5D vol_shock {vol_shock:.2f} > max {self.max_vol_shock:.2f}")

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

        spx_gap_atr = 0.0
        vix_1d_chg = 0.0
        if self.require_macro_filter:
            spx_ok, spx_gap_atr, spx_reason = await self._check_spx_open_gap(
                session,
                utc_now=utc_now,
                et_date=et_now.date(),
                eff_settings=eff_settings,
                trading_cfg=trading_cfg,
            )
            if not spx_ok:
                return self._invalid(symbol, spx_reason)
            vix_ok, vix_1d_chg, vix_reason = await _load_vix_1d_chg(session, utc_now)
            if not vix_ok:
                return self._invalid(symbol, vix_reason)
            if vix_1d_chg < self.min_vix_1d_chg:
                return self._invalid(symbol, f"VIX 1d change {vix_1d_chg:+.3f} < min {self.min_vix_1d_chg:+.3f}")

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

        hold_days = max(1, int(self.max_hold_trading_days))
        is_eod = self.exit_style_mode == "equity_intraday_eod"
        trailing_ov: dict[str, Any] = (
            {
                "mode": "equity_intraday_eod",
                "skip_trade_plan": True,
                "exempt_friday_close": True,
                "exempt_usd_news_close": True,
            }
            if is_eod
            else {
                "mode": "equity_sma5_d1",
                "max_hold_trading_days": hold_days,
                "skip_trade_plan": True,
                "exempt_friday_close": True,
                "exempt_usd_news_close": True,
            }
        )
        return EdgeSignal(
            strategy_id=self.strategy_id,
            symbol=symbol,
            direction="sell",
            valid=True,
            confidence=0.72,
            entry_price=entry_px,
            stop_loss=sl,
            take_profit=tp,
            max_hold_minutes=420 if is_eod else hold_days * 1440,
            ttl_minutes=60,
            factor_family=self.factor_family,
            force_session_close=is_eod,
            exit_style="equity_intraday_eod" if is_eod else "equity_sma5_d1",
            rationale=(
                f"E8 Bear {'Intraday EOD' if is_eod else 'Swing'} Short {gap_atr:+.2f} ATR "
                f"(Close {prev_close:.2f}<SMA50 {sma50:.2f}<SMA200 {sma200:.2f}, {'15:55 ET' if is_eod else f'SMA5/{hold_days}D'})"
            ),
            tags=["equity_cfd", "bear_eod_short" if is_eod else "bear_swing_short_sma5"],
            meta={
                "pretrade_profile": "equity_intraday_gap",
                "macro_gate_exempt": True,
                "slot_decay_eligible": True,
                "regime": "bear_eod_short" if is_eod else "bear_swing_short",
                "ranking_score": round(gap_atr, 6),
                "atr": round(atr14, 4),
                "gap_atr": round(gap_atr, 3),
                "vol_shock": round(vol_shock, 4),
                "spx_gap_atr": round(spx_gap_atr, 3),
                "vix_1d_chg": round(vix_1d_chg, 4),
                "max_hold_trading_days": 1 if is_eod else hold_days,
                "trailing_override": trailing_ov,
            },
        )


__all__ = ["EquityGapFadeBearShortStrategy"]
