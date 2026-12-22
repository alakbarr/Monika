"""E3 Crypto Asymmetric D1 Multi-EMA Trend Strategy (long-only BTCUSD/ETHUSD/SOLUSD)."""

from __future__ import annotations

from datetime import datetime, timezone
import logging
import math
from typing import Any, Optional

import pandas as pd

from monika.application.analysis.calculators.macro_regime_grounding import evaluate_macro_intermarket_gate
from monika.application.analysis.strategies.base_strategy import EdgeSignal, EdgeStrategy
from monika.application.analysis.strategies.registry import StrategyRegistry
import monika.core.primitives.clock as clock
from monika.domain.execution.market_friction import default_friction_for_symbol
from monika.domain.market.instrument_identity import canonical_symbol
from monika.domain.ports.macro_data_port import get_macro_data_port
from monika.domain.risk.position_sizing import get_instrument_spec

logger = logging.getLogger("TradingAgent.CryptoAsymmetricTrend")

CRYPTO_TREND_SYMBOLS: frozenset[str] = frozenset({"BTCUSD", "ETHUSD", "SOLUSD"})


@StrategyRegistry.register
class CryptoAsymmetricTrendStrategy(EdgeStrategy):
    """Long-only D1 multi-EMA trend with SMA200 bull gate, VIX<=26, DXY/SMA50<=1.025, and non-choking trail."""

    strategy_id: str = "crypto_asymmetric_trend"
    applicable_symbols: set[str] = set(CRYPTO_TREND_SYMBOLS)
    compatible_regimes: set[str] = {"ALL"}
    factor_family: str = "trend_crypto"
    entry_timeframe: str = "D1"
    min_sample_size: int = 30
    is_24_7: bool = True

    def __init__(self, settings: Optional[dict[str, Any]] = None, *args: Any, **kwargs: Any) -> None:
        super().__init__(settings or {}, *args, **kwargs)
        self.min_forecast: float = float(self.cfg.get("min_forecast", 0.25))
        self.min_d1_bars: int = int(self.cfg.get("min_d1_bars", 205))
        self.max_friction_sl_ratio: float = float(self.cfg.get("max_friction_sl_ratio", 0.12))
        self.atr_sl_mult: float = float(self.cfg.get("atr_sl_mult", 2.2))
        self.atr_tp_mult: float = float(self.cfg.get("atr_tp_mult", 5.5))
        self.trail_mult: float = float(self.cfg.get("trail_mult", 2.5))
        self.trail_trigger_r: float = float(self.cfg.get("trail_trigger_r", 1.8))
        self.max_hold_calendar_days: int = int(self.cfg.get("max_hold_calendar_days", 45))
        self.vix_max: float = float(self.cfg.get("vix_max", 26.0))
        self.dxy_sma50_ratio_max: float = float(self.cfg.get("dxy_sma50_ratio_max", 1.025))
        self.require_macro_filter: bool = bool(self.cfg.get("require_macro_filter", True))

    def is_enabled(self, symbol: str) -> bool:
        if "enabled" in self.cfg and not self.cfg.get("enabled", True):
            return False
        raw_syms = self.cfg.get("applicable_symbols")
        allowed = {canonical_symbol(str(s)) for s in raw_syms} if isinstance(raw_syms, list) else CRYPTO_TREND_SYMBOLS
        return canonical_symbol(symbol) in allowed

    @staticmethod
    def _invalid(symbol: str, reason: str) -> EdgeSignal:
        return EdgeSignal(
            strategy_id="crypto_asymmetric_trend",
            symbol=symbol,
            direction=None,
            valid=False,
            confidence=0.0,
            factor_family="trend_crypto",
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
        if canonical_symbol(symbol) not in CRYPTO_TREND_SYMBOLS:
            return self._invalid(symbol, f"{symbol} is not in E3 crypto trend universe")

        now = as_of or clock.now()
        utc_now = now.replace(tzinfo=timezone.utc) if now.tzinfo is None else now.astimezone(timezone.utc)

        fetch_limit = max(220, self.min_d1_bars + 15)
        bars = await self.get_historical_candles(session, symbol, "D1", fetch_limit, as_of=utc_now, closed_only=True)
        if len(bars) < self.min_d1_bars:
            return self._invalid(symbol, f"Insufficient closed D1 bars ({len(bars)} < {self.min_d1_bars})")

        close_s = pd.Series([float(b.close) for b in bars], dtype=float)
        if not bool((close_s > 0.0).all()) or not bool(close_s.apply(math.isfinite).all()):
            return self._invalid(symbol, "Non-positive or non-finite crypto D1 close")

        prev_close = float(close_s.iloc[-1])
        sma200 = float(close_s.iloc[-200:].mean())
        if prev_close <= sma200:
            return self._invalid(symbol, f"Crypto close {prev_close:.2f} <= SMA200 {sma200:.2f} (not secular bull)")

        std_px = float(close_s.diff().rolling(20).std(ddof=1).iloc[-1])
        if not math.isfinite(std_px) or std_px <= 0.0:
            return self._invalid(symbol, "Zero or non-finite 20D price diff std")

        def _ema_fc(fast: int, slow: int) -> float:
            diff_val = float(
                close_s.ewm(span=fast, adjust=False).mean().iloc[-1]
                - close_s.ewm(span=slow, adjust=False).mean().iloc[-1]
            )
            return max(-2.0, min(2.0, diff_val / std_px))

        raw_fc = (_ema_fc(5, 20) + _ema_fc(12, 48) + _ema_fc(24, 96)) / 3.0
        if raw_fc <= self.min_forecast:
            return self._invalid(symbol, f"Crypto trend forecast {raw_fc:.3f} <= {self.min_forecast:.2f}")

        gate_telemetry: dict[str, Any] = {}
        if self.require_macro_filter:
            gate_ok, gate_reason, gate_telemetry = await evaluate_macro_intermarket_gate(
                symbol=canonical_symbol(symbol),
                strategy_id=self.strategy_id,
                as_of=utc_now,
                macro_data=get_macro_data_port(session),
                vix_max=self.vix_max,
                require_dxy_soft=True,
                dxy_sma50_ratio_max=self.dxy_sma50_ratio_max,
                check_tier1_macro_blackout=False,
                fail_closed_on_missing_port=True,
            )
            if not gate_ok:
                return self._invalid(symbol, f"Macro regime gate blocked: {gate_reason}")

        atr14 = EdgeStrategy.compute_atr(bars[-30:], period=14)
        if not math.isfinite(atr14) or atr14 <= 0.0:
            return self._invalid(symbol, "Zero or non-finite D1 ATR14")

        spec = get_instrument_spec(symbol)
        if spec is None or float(spec.pip_size) <= 0.0:
            return self._invalid(symbol, f"Instrument spec missing or invalid pip_size for {symbol}")
        fric = default_friction_for_symbol(symbol)
        rt_cost = (float(fric["spread_pips"]) + 2.0 * float(fric["slippage_pips"])) * float(spec.pip_size)
        sl_dist = self.atr_sl_mult * atr14
        if (rt_cost / sl_dist) > self.max_friction_sl_ratio:
            return self._invalid(
                symbol, f"Round-trip friction {rt_cost / sl_dist:.3f} > {self.max_friction_sl_ratio:.2f}"
            )

        entry_px = round(prev_close, 4)
        sl = round(max(0.0001, entry_px - sl_dist), 4)
        tp = round(entry_px + self.atr_tp_mult * atr14, 4)
        if sl >= entry_px or tp <= entry_px:
            return self._invalid(symbol, f"Invalid long SL/TP geometry entry={entry_px} sl={sl} tp={tp}")

        return EdgeSignal(
            strategy_id=self.strategy_id,
            symbol=symbol,
            direction="buy",
            valid=True,
            confidence=0.70,
            entry_price=entry_px,
            stop_loss=sl,
            take_profit=tp,
            max_hold_minutes=self.max_hold_calendar_days * 1440,
            ttl_minutes=120,
            factor_family=self.factor_family,
            exit_style="d1_atr_trail",
            rationale=(
                f"E3 Crypto Asymmetric Trend LONG (fc={raw_fc:.3f}, Close {prev_close:.2f}>SMA200 {sma200:.2f}, "
                f"ATR14={atr14:.2f})"
            ),
            tags=["crypto_d1", "asymmetric_trend"],
            meta={
                "pretrade_profile": "cta_d1_trend",
                "macro_gate_exempt": True,
                "regime": "crypto_secular_bull",
                "macro_gate_telemetry": gate_telemetry,
                "sma200": round(sma200, 4),
                "ranking_score": round(raw_fc, 6),
                "atr": round(atr14, 5),
                "trend_forecast": round(raw_fc, 4),
                "trailing_override": {
                    "mode": "d1_atr_trail",
                    "trail_mult": self.trail_mult,
                    "trail_trigger_r": self.trail_trigger_r,
                    "allow_breakeven": False,
                    "max_hold_calendar_days": self.max_hold_calendar_days,
                    "skip_trade_plan": True,
                    "exempt_friday_close": True,
                    "exempt_usd_news_close": True,
                },
            },
        )


__all__ = ["CRYPTO_TREND_SYMBOLS", "CryptoAsymmetricTrendStrategy"]
