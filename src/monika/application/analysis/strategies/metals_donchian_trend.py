from __future__ import annotations

from datetime import datetime, timezone
import logging
import math
from typing import Any, Optional

import pandas as pd

from monika.application.analysis.calculators.macro_regime_grounding import evaluate_macro_intermarket_gate
from monika.application.analysis.strategies.base_strategy import CandleDict, EdgeSignal, EdgeStrategy
from monika.application.analysis.strategies.registry import StrategyRegistry
import monika.core.primitives.clock as clock
from monika.domain.indicators.classic import compute_adx
from monika.domain.market.instrument_identity import resolve_instrument_identity
from monika.domain.ports.macro_data_port import get_macro_data_port

logger = logging.getLogger("TradingAgent.MetalsDonchianTrend")


def check_h4_donchian_breakout(
    closed_h4: list[CandleDict],
    *,
    don_period: int,
    adx_min: float = 0.0,
    er_min: float = 0.0,
) -> tuple[bool, str, float, float]:
    """Shared pure H4 Donchian(20) shift(1) fresh BUY breakout check -> `(ok, reason, h4_atr, entry_close)`."""
    if len(closed_h4) < don_period + 3:
        return False, f"Insufficient closed H4 bars ({len(closed_h4)})", 0.0, 0.0
    h4_atr = EdgeStrategy.compute_atr(closed_h4[-25:], period=14)
    if not math.isfinite(h4_atr) or h4_atr <= 0.0:
        return False, "Zero ATR on H4 bars", 0.0, 0.0

    sig_bar = closed_h4[-1]
    prev_bar = closed_h4[-2]
    gap = abs(float(sig_bar.open) - float(prev_bar.close))
    if gap > 0.50 * h4_atr:
        return False, f"H4 breakout gap {gap:.3f} > 0.50*H4_ATR", 0.0, 0.0

    lookback_win = closed_h4[-(don_period + 1) : -1]
    prev_win = closed_h4[-(don_period + 2) : -2]
    don_high = max(float(b.high) for b in lookback_win)
    prev_don_high = max(float(b.high) for b in prev_win)
    sig_close = float(sig_bar.close)
    prev_close = float(prev_bar.close)

    if not (sig_close > don_high and prev_close <= prev_don_high):
        return False, f"No fresh H4 Donchian({don_period}) BUY breakout", 0.0, 0.0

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
            return False, f"H4 ADX14 {adx_val:.1f} below adx_min {adx_min:.1f}", 0.0, 0.0

    if er_min > 0.0:
        er_closes = [float(b.close) for b in closed_h4[-(don_period + 1) :]]
        path_sum = sum(abs(er_closes[i] - er_closes[i - 1]) for i in range(1, len(er_closes)))
        er_val = (abs(er_closes[-1] - er_closes[0]) / path_sum) if path_sum > 1e-12 else 0.0
        if er_val < er_min:
            return False, f"H4 Efficiency Ratio {er_val:.2f} below er_min {er_min:.2f}", 0.0, 0.0

    return True, "ok", h4_atr, sig_close


@StrategyRegistry.register
class MetalsDonchianTrendStrategy(EdgeStrategy):
    """
    S3 H4 Donchian(20) Breakout Trend-Following across XAUUSD, XAGUSD, XAUEUR, XAUGBP & XAGEUR.
    Causal signal: H4 close > Donchian(20) shift(1) aligned with 260-bar closed D1 Close > EMA20 > EMA50,
    52w high proximity >= 0.96, DXY <= 1.015*SMA50 (*USD pairs), skipping 20-23 UTC rollover hours & gaps > 0.5*ATR,
    SL = 1.5*H4_ATR, TP = 5.0*SL (7.5*H4_ATR), managed via H4 EMA20 trailing (1.2R trigger).
    """

    strategy_id: str = "metals_donchian_trend"
    applicable_symbols: set[str] = {"XAUUSD", "XAGUSD", "XAUEUR", "XAUGBP", "XAGEUR"}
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
        if not ident.is_24_7 and utc_now.hour in (20, 21, 22, 23):
            return self._invalid(symbol, f"Skipped rollover/thin liquidity window ({utc_now.hour:02d}:00 UTC)")

        don_period = int(self.cfg.get("donchian_period", self.donchian_period))
        h4_bars = await self.get_historical_candles(
            session, sym_up, "H4", don_period + 30, as_of=utc_now, closed_only=True
        )
        d1_bars = await self.get_historical_candles(session, sym_up, "D1", 280, as_of=utc_now, closed_only=True)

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

        if len(closed_h4) < don_period + 3 or len(closed_d1) < 260:
            return self._invalid(
                symbol,
                f"Insufficient closed bars (H4={len(closed_h4)}, D1={len(closed_d1)} < 260)",
            )

        d1_closes = [float(b.close) for b in closed_d1]
        d1_ema20 = EdgeStrategy.compute_ema(d1_closes, 20)
        d1_ema50 = EdgeStrategy.compute_ema(d1_closes, 50)
        d1_last = float(d1_closes[-1])
        if not (d1_last > d1_ema20 > d1_ema50):
            return self._invalid(
                symbol,
                f"D1 trend stack misaligned (Close={d1_last:.2f}, EMA20={d1_ema20:.2f}, EMA50={d1_ema50:.2f})",
            )

        high_52w = max(float(b.high) for b in closed_d1[-260:])
        prox_52w_min = float(self.cfg.get("prox_52w_min", 0.96))
        prox_52w = (d1_last / high_52w) if high_52w > 0.0 else 0.0
        if prox_52w < prox_52w_min:
            return self._invalid(symbol, f"52w high proximity {prox_52w:.3f} < {prox_52w_min:.2f}")

        ok_brk, brk_reason, h4_atr, sig_close = check_h4_donchian_breakout(
            closed_h4,
            don_period=don_period,
            adx_min=float(self.cfg.get("adx_min", self.adx_min)),
            er_min=float(self.cfg.get("er_min", self.er_min)),
        )
        if not ok_brk:
            return self._invalid(symbol, brk_reason)

        dxy_ratio_max = float(self.cfg.get("dxy_sma50_ratio_max", 1.015))
        gate_ok, gate_reason, gate_telemetry = await evaluate_macro_intermarket_gate(
            symbol=sym_up,
            strategy_id=self.strategy_id,
            as_of=utc_now,
            macro_data=get_macro_data_port(session),
            require_dxy_soft=bool(self.cfg.get("require_dxy_soft", True)),
            dxy_sma50_ratio_max=dxy_ratio_max,
            check_tier1_macro_blackout=True,
            fail_closed_on_missing_port=bool(self.cfg.get("require_macro_intermarket_gate", True)),
        )
        if not gate_ok:
            return self._invalid(symbol, f"Macro intermarket gate blocked: {gate_reason}")

        digits = max(3, int(ident.digits)) if sym_up.startswith("XAG") else int(ident.digits)
        sl_dist = 1.5 * h4_atr
        tp_dist = 5.0 * sl_dist
        entry_px = round(sig_close, digits)
        sl = round(entry_px - sl_dist, digits)
        tp = round(entry_px + tp_dist, digits)
        if sl <= 0.0 or tp <= 0.0:
            return self._invalid(symbol, f"Degenerate SL/TP calculated (sl={sl}, tp={tp})")

        trail_trigger_r = float(self.cfg.get("trail_trigger_r", self.trail_trigger_r))
        max_hold_hours = float(self.cfg.get("max_hold_hours", self.max_hold_hours))

        return EdgeSignal(
            strategy_id=self.strategy_id,
            symbol=sym_up,
            direction="buy",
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
                f"S3 H4 Donchian({don_period}) BUY @ {entry_px:.{digits}f} "
                f"(D1 {d1_last:.2f}>EMA20 {d1_ema20:.2f}>EMA50 {d1_ema50:.2f}, prox52w={prox_52w:.3f})"
            ),
            tags=["trend", "metals", "donchian_h4"],
            meta={
                "slot_decay_eligible": True,
                "macro_gate_exempt": True,
                "intermarket_macro_gate_passed": True,
                "macro_gate_telemetry": gate_telemetry,
                "pretrade_profile": "metals_h4_don20",
                "regime": "metals_donchian_bull",
                "prox_52w": round(prox_52w, 4),
                "atr": round(h4_atr, 4),
                "trailing_override": {
                    "mode": "metals_h4_ema20_trail",
                    "trail_trigger_r": trail_trigger_r,
                    "trail_ema_period": 20,
                    "trail_atr_mult": 0.5,
                    "allow_breakeven": False,
                    "max_hold_hours": max_hold_hours,
                    "skip_trade_plan": True,
                    "exempt_friday_close": True,
                    "exempt_usd_news_close": True,
                },
            },
        )
