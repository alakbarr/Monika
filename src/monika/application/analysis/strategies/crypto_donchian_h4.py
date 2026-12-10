from __future__ import annotations

from datetime import datetime, timezone
import logging
from typing import Any, Optional

from monika.application.analysis.calculators.macro_regime_grounding import evaluate_macro_intermarket_gate
from monika.application.analysis.strategies.base_strategy import EdgeSignal, EdgeStrategy
from monika.application.analysis.strategies.connors_rsi2_equity import _bar_et_date
from monika.application.analysis.strategies.metals_donchian_trend import check_h4_donchian_breakout
from monika.application.analysis.strategies.registry import StrategyRegistry
import monika.core.primitives.clock as clock
from monika.domain.market.instrument_identity import resolve_instrument_identity
from monika.domain.ports.macro_data_port import get_macro_data_port

logger = logging.getLogger("TradingAgent.CryptoDonchianH4")


@StrategyRegistry.register
class CryptoDonchianH4Strategy(EdgeStrategy):
    """
    S4 24/7 H4 Donchian(20) Trend-Following Strategy for BTCUSD, ETHUSD & SOLUSD.
    Causal rules: D1 Close > EMA20 > EMA50, US500 D1 Close > SMA200, VIX < 28.0,
    H4 Close > Donchian(20) shift(1) fresh breakout with Gap <= 0.5*ATR,
    SL = 1.5*H4_ATR, TP = 7.5*H4_ATR (5.00 R:R), managed via H4 EMA20 trail (1.2R arm, 192h cap).
    """

    strategy_id: str = "crypto_donchian_h4"
    applicable_symbols: set[str] = {"BTCUSD", "ETHUSD", "SOLUSD"}
    compatible_regimes: set[str] = {"ALL"}
    factor_family: str = "trend_crypto"
    entry_timeframe: str = "H4"
    min_sample_size: int = 30

    def __init__(self, settings: Optional[dict[str, Any]] = None, *args: Any, **kwargs: Any) -> None:
        super().__init__(settings or {}, *args, **kwargs)
        self.donchian_period: int = int(self.cfg.get("donchian_period", 20))
        self.trail_trigger_r: float = float(self.cfg.get("trail_trigger_r", 1.2))
        self.max_hold_hours: float = float(self.cfg.get("max_hold_hours", 192.0))
        self.vix_max: float = float(self.cfg.get("vix_max", 28.0))

    def _effective_symbols(self) -> set[str]:
        cfg_syms = self.cfg.get("applicable_symbols")
        if isinstance(cfg_syms, (list, tuple, set)) and cfg_syms:
            return {str(s).strip().upper() for s in cfg_syms if s}
        return set(self.applicable_symbols)

    @staticmethod
    def _invalid(symbol: str, reason: str) -> EdgeSignal:
        return EdgeSignal(
            strategy_id="crypto_donchian_h4",
            symbol=symbol,
            direction=None,
            valid=False,
            confidence=0.0,
            factor_family="trend_crypto",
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
            return self._invalid(symbol, f"{symbol} not in crypto Donchian H4 universe")

        now = as_of or clock.now()
        utc_now = now.replace(tzinfo=timezone.utc) if now.tzinfo is None else now.astimezone(timezone.utc)
        don_period = int(self.cfg.get("donchian_period", self.donchian_period))

        h4_bars = await self.get_historical_candles(
            session, sym_up, "H4", don_period + 30, as_of=utc_now, closed_only=True
        )
        d1_bars = await self.get_historical_candles(session, sym_up, "D1", 70, as_of=utc_now, closed_only=True)
        spx_bars = await self.get_historical_candles(session, "US500", "D1", 220, as_of=utc_now, closed_only=True)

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
        et_date = utc_now.date()
        closed_spx = [b for b in spx_bars if (sbd := _bar_et_date(b)) is None or sbd <= et_date]

        if len(closed_d1) < 52 or len(closed_spx) < 200:
            return self._invalid(
                symbol,
                f"Insufficient closed D1 history (crypto={len(closed_d1)} < 52, US500={len(closed_spx)} < 200)",
            )

        d1_closes = [float(b.close) for b in closed_d1]
        d1_ema20 = EdgeStrategy.compute_ema(d1_closes, 20)
        d1_ema50 = EdgeStrategy.compute_ema(d1_closes, 50)
        d1_last = float(d1_closes[-1])
        if not (d1_last > d1_ema20 > d1_ema50):
            return self._invalid(
                symbol,
                f"Crypto D1 trend misaligned (Close={d1_last:.2f}, EMA20={d1_ema20:.2f}, EMA50={d1_ema50:.2f})",
            )

        spx_closes = [float(b.close) for b in closed_spx[-200:]]
        spx_last = float(spx_closes[-1])
        spx_sma200 = sum(spx_closes) / 200.0

        ok_brk, brk_reason, h4_atr, sig_close = check_h4_donchian_breakout(
            closed_h4,
            don_period=don_period,
            adx_min=float(self.cfg.get("adx_min", 0.0)),
            er_min=float(self.cfg.get("er_min", 0.0)),
        )
        if not ok_brk:
            return self._invalid(symbol, brk_reason)

        vix_cap = float(self.cfg.get("vix_max", self.vix_max))
        gate_ok, gate_reason, gate_telemetry = await evaluate_macro_intermarket_gate(
            symbol=sym_up,
            strategy_id=self.strategy_id,
            as_of=utc_now,
            macro_data=get_macro_data_port(session),
            vix_max=vix_cap,
            vix_strict_lt=True,
            spx_close=spx_last,
            spx_sma200=spx_sma200,
            require_spx_above_sma200=True,
            check_tier1_macro_blackout=True,
            fail_closed_on_missing_port=bool(self.cfg.get("require_macro_intermarket_gate", True)),
        )
        if not gate_ok:
            return self._invalid(symbol, f"Macro intermarket gate blocked: {gate_reason}")

        ident = resolve_instrument_identity(sym_up)
        digits = int(ident.digits)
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
                f"S4 Crypto H4 Donchian({don_period}) BUY @ {entry_px:.{digits}f} "
                f"(D1 {d1_last:.2f}>EMA20 {d1_ema20:.2f}>EMA50 {d1_ema50:.2f}, US500 {spx_last:.1f}>SMA200)"
            ),
            tags=["trend", "crypto", "donchian_h4"],
            meta={
                "slot_decay_eligible": True,
                "macro_gate_exempt": True,
                "intermarket_macro_gate_passed": True,
                "macro_gate_telemetry": gate_telemetry,
                "pretrade_profile": "crypto_h4_don20",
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
