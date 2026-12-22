from __future__ import annotations

from datetime import datetime, timedelta, timezone
from functools import lru_cache
import json
import logging
import math
import os
from typing import Any, Optional
from zoneinfo import ZoneInfo

import numpy as np

from monika.application.analysis.calculators.macro_regime_grounding import evaluate_macro_intermarket_gate
from monika.application.analysis.strategies.base_strategy import CandleDict, EdgeSignal, EdgeStrategy
from monika.application.analysis.strategies.registry import StrategyRegistry
from monika.application.validation.data_validator import _is_nyse_holiday
from monika.core.paths import get_config_seed_dir, get_repo_root, is_packaged_runtime, resolve_config_path
import monika.core.primitives.clock as clock
from monika.domain.market.instrument_identity import is_equity_cfd_symbol, strip_broker_affixes
from monika.domain.ports.macro_data_port import get_macro_data_port

logger = logging.getLogger("TradingAgent.ConnorsRsi2Equity")
_NY_TZ = ZoneInfo("America/New_York")


@lru_cache(maxsize=1)
def _load_equity_universe_symbols() -> set[str]:
    if os.environ.get("MONIKA_HOME", "").strip() or is_packaged_runtime():
        path = resolve_config_path("universes/us_equities_303.json")
        if not path.is_file():
            path = get_config_seed_dir() / "universes" / "us_equities_303.json"
    else:
        path = get_repo_root() / "config" / "universes" / "us_equities_303.json"
    if not path.is_file():
        return set()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        items = raw.get("symbols", raw) if isinstance(raw, dict) else raw
        out: set[str] = set()
        for item in items:
            sym = item.get("symbol") if isinstance(item, dict) else item
            if sym:
                out.add(str(sym).strip().upper())
        return out
    except Exception:
        return set()


def _bar_et_date(bar: CandleDict):
    """Map an equity D1 candle timestamp (MT5 midnight/broker-shifted UTC or NY intraday UTC) to its NYSE session date."""
    dt = EdgeStrategy.parse_candle_utc(bar.get("timestamp"))
    if dt is None:
        return None
    if dt.hour in (21, 22, 23):
        return (dt + timedelta(hours=4)).date()
    if dt.hour == 0 and dt.minute == 0:
        return dt.date()
    return dt.astimezone(_NY_TZ).date()


def _resolve_live_open_quote(
    symbol: str,
    *,
    eff_settings: dict[str, Any],
    trading_cfg: dict[str, Any],
    today_bar: Optional[CandleDict],
    prev_close: float,
    assumed_spread_usd: float = 0.0,
    direction: str = "buy",
    as_of: Optional[datetime] = None,
) -> tuple[float, float, bool]:
    """Resolve current open quote `(open_quote, spread, genuine_open)` strictly without look-ahead."""
    live_ticks = (
        eff_settings.get("_live_ticks")
        or (trading_cfg.get("_live_ticks") if isinstance(trading_cfg, dict) else None)
        or {}
    )
    tick_info = live_ticks.get(symbol) if isinstance(live_ticks, dict) else None
    if not tick_info and not clock.is_simulated():
        try:
            from monika.application.services.market_snapshot_service import MarketSnapshotService

            snap_svc = MarketSnapshotService.get_instance()
            snap = snap_svc.get_snapshot(symbol, "OPEN_QUOTE") or snap_svc.get_snapshot(symbol, "D1")
            snap_px = (
                float(snap.get("close", 0.0) or 0.0)
                if isinstance(snap, dict)
                else float(getattr(snap, "close", 0.0) or 0.0)
            )
            if snap_px > 0:
                snap_ind = (
                    snap.get("indicators", {}) if isinstance(snap, dict) else (getattr(snap, "indicators", None) or {})
                )
                ask_raw = (
                    snap_ind.get("ask")
                    or (snap.get("ask") if isinstance(snap, dict) else getattr(snap, "ask", 0.0))
                    or snap_px
                )
                bid_raw = (
                    snap_ind.get("bid")
                    or (snap.get("bid") if isinstance(snap, dict) else getattr(snap, "bid", 0.0))
                    or snap_px
                )
                ask_px = float(ask_raw) if float(ask_raw or 0.0) > 0 else snap_px
                bid_px = float(bid_raw) if float(bid_raw or 0.0) > 0 else snap_px
                tick_info = {"ask": ask_px, "bid": bid_px}
        except Exception as exc:
            logger.debug("ConnorsRsi2Equity MT5 tick quote lookup skipped for %s: %s", symbol, exc)

    if str(direction).lower() == "sell":
        if isinstance(tick_info, dict):
            raw_bid = tick_info.get("bid")
            raw_ask = tick_info.get("ask")
            if (
                raw_bid is not None
                and raw_ask is not None
                and not isinstance(raw_bid, bool)
                and not isinstance(raw_ask, bool)
            ):
                bid_f = float(raw_bid)
                ask_f = float(raw_ask)
                if math.isfinite(bid_f) and math.isfinite(ask_f) and bid_f > 0.0 and ask_f > bid_f:
                    return bid_f, ask_f - bid_f, True
        if as_of is not None and today_bar is not None and float(today_bar.open) > 0:
            return float(today_bar.open), assumed_spread_usd, True
        return prev_close, 0.0, False

    if isinstance(tick_info, dict) and float(tick_info.get("ask", 0.0) or 0.0) > 0:
        open_quote = float(tick_info["ask"])
        bid_px = float(tick_info.get("bid", open_quote) or open_quote)
        return open_quote, max(0.0, open_quote - bid_px), True
    if today_bar is not None and float(today_bar.open) > 0:
        return float(today_bar.open), assumed_spread_usd, True
    return prev_close, assumed_spread_usd, False


@StrategyRegistry.register
class ConnorsRsi2EquityStrategy(EdgeStrategy):
    """
    S1 Connors RSI(2) D1 Mean-Reversion Pullback Strategy across 303 US Equity CFDs.
    Causal rules: US500 > SMA50, SPX_RSI2 <= 35, SPX_Gap < 0.15 ATR, VIX <= 33, NO EQ_EARN +-24h,
    Stock > SMA150, Price >= $10, ATR% >= 3%, Gap in [-1.8, -0.20] ATR, RSI(2) <= 20,
    evaluated at NYSE Cash Open (09:30-09:40 ET), SL = 3.0*ATR14, TP = 4.5*ATR14 (1.50 R:R),
    managed via +2.0 ATR profit-lock / 15:55 ET D1 SMA(5) / max 8 trading days exit.
    """

    strategy_id: str = "connors_rsi2_equity"
    applicable_symbols: set[str] = _load_equity_universe_symbols()
    compatible_regimes: set[str] = {"ALL"}
    factor_family: str = "mean_reversion_equity"
    entry_timeframe: str = "D1"
    min_sample_size: int = 50

    def __init__(self, settings: Optional[dict[str, Any]] = None, *args: Any, **kwargs: Any) -> None:
        super().__init__(settings or {}, *args, **kwargs)
        self.rsi_period: int = 2
        self.rsi_entry_max: float = float(self.cfg.get("rsi_entry_max", 20.0))
        self.atr_sl_mult: float = float(self.cfg.get("atr_sl_mult", 3.0))
        self.atr_tp_mult: float = float(self.cfg.get("atr_tp_mult", 4.5))
        self.max_hold_trading_days: int = int(self.cfg.get("max_hold_trading_days", 8))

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
            strategy_id="connors_rsi2_equity",
            symbol=symbol,
            direction=None,
            valid=False,
            confidence=0.0,
            factor_family="mean_reversion_equity",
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
        spx_bars = await self.get_historical_candles(session, "US500", "D1", 70, as_of=utc_now, closed_only=False)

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

        if len(closed_eq) < 152 or len(closed_spx) < 50:
            return self._invalid(symbol, f"Insufficient closed D1 history (eq={len(closed_eq)}, spx={len(closed_spx)})")

        spx_closes = np.array([float(b.close) for b in closed_spx], dtype=float)
        if not np.all(np.isfinite(spx_closes[-60:])) or np.any(spx_closes[-60:] <= 0.0):
            return self._invalid(symbol, "Non-positive or non-finite US500 close price")
        spx_close_last = float(spx_closes[-1])
        spx_sma50 = float(np.mean(spx_closes[-50:]))
        if spx_close_last <= spx_sma50:
            return self._invalid(symbol, f"US500 {spx_close_last:.2f} <= SMA50 {spx_sma50:.2f}")
        spx_rsi2_max = self.cfg.get("spx_rsi2_max", 35.0)
        if spx_rsi2_max is not None:
            spx_rsi2 = EdgeStrategy.compute_rsi(spx_closes[-60:], period=2, method="wilder", min_bars=4)
            if not math.isfinite(spx_rsi2) or spx_rsi2 > float(spx_rsi2_max):
                return self._invalid(
                    symbol, f"US500 RSI(2)={spx_rsi2:.1f} > {float(spx_rsi2_max):.0f} (no index stress)"
                )

        spx_max_open_gap = self.cfg.get("spx_max_open_gap_atr", 0.15)
        if spx_max_open_gap is not None:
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
            if spx_gap_atr >= float(spx_max_open_gap):
                return self._invalid(
                    symbol, f"US500 open gap {spx_gap_atr:+.2f} ATR >= {float(spx_max_open_gap):+.2f} ATR"
                )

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

        rsi_entry_max = float(self.cfg.get("rsi_entry_max", self.rsi_entry_max))
        rsi2 = EdgeStrategy.compute_rsi(eq_closes[-60:], period=2, method="wilder", min_bars=4)
        if not math.isfinite(rsi2) or rsi2 > rsi_entry_max:
            return self._invalid(symbol, f"Connors RSI(2)={rsi2:.2f} > threshold {rsi_entry_max:.1f}")

        atr14 = EdgeStrategy.compute_atr(closed_eq[-30:], period=14)
        if not math.isfinite(atr14) or atr14 <= 0.0:
            return self._invalid(symbol, "Zero or negative ATR14 on D1 bars")
        max_atr_pct = float(self.cfg.get("max_atr_pct", 0.12))
        if (atr14 / prev_close) > max_atr_pct:
            return self._invalid(symbol, f"ATR14/Close {atr14 / prev_close:.2%} exceeds {max_atr_pct:.0%} cap")
        min_atr_pct = float(self.cfg.get("min_atr_pct", 0.03))
        if (atr14 / prev_close) < min_atr_pct:
            return self._invalid(symbol, f"ATR14/Close {atr14 / prev_close:.2%} below {min_atr_pct:.0%} floor")

        ret60 = float((eq_closes[-1] / eq_closes[-61]) - 1.0)
        rets20 = np.diff(eq_closes[-21:]) / eq_closes[-21:-1]
        vol20 = float(np.std(rets20, ddof=1)) if len(rets20) >= 2 else 0.0
        sharpe_mom_60d = (
            round(ret60 / (vol20 * math.sqrt(60.0)), 6)
            if math.isfinite(vol20) and vol20 > 1e-9 and math.isfinite(ret60)
            else 0.0
        )

        open_quote, spread, genuine_open = _resolve_live_open_quote(
            symbol,
            eff_settings=eff_settings,
            trading_cfg=trading_cfg,
            today_bar=today_bar,
            prev_close=prev_close,
            assumed_spread_usd=float(self.cfg.get("assumed_spread_usd", 0.0)),
        )

        gap_dist = abs(open_quote - prev_close)
        if gap_dist > 1.8 * atr14:
            return self._invalid(symbol, f"NYSE opening gap {gap_dist:.2f} > 1.8*ATR14 ({1.8 * atr14:.2f})")
        min_open_gap_atr = self.cfg.get("min_open_gap_atr", -1.8)
        max_open_gap_atr = self.cfg.get("max_open_gap_atr", -0.20)
        if min_open_gap_atr is not None or max_open_gap_atr is not None:
            if not genuine_open:
                return self._invalid(symbol, "Open-gap filter requires a genuine open quote (fail closed)")
            gap_atr = (open_quote - prev_close) / atr14
            if min_open_gap_atr is not None and gap_atr < float(min_open_gap_atr):
                return self._invalid(symbol, f"Open gap {gap_atr:+.2f} ATR < min {float(min_open_gap_atr):+.2f} ATR")
            if max_open_gap_atr is not None and gap_atr > float(max_open_gap_atr):
                return self._invalid(symbol, f"Open gap {gap_atr:+.2f} ATR > max {float(max_open_gap_atr):+.2f} ATR")

        atr_sl_mult = float(self.cfg.get("atr_sl_mult", self.atr_sl_mult))
        atr_tp_mult = float(self.cfg.get("atr_tp_mult", self.atr_tp_mult))
        min_rr = float(risk_cfg.get("min_rr_ratio", 1.5) if isinstance(risk_cfg, dict) else 1.5)

        sl_dist = max(0.05, atr_sl_mult * atr14)
        if spread > 0.0 and (spread / sl_dist) > 0.20:
            return self._invalid(symbol, f"Spread friction {spread / sl_dist:.1%} exceeds 20% floor")

        vix_max = self.cfg.get("vix_max", 33.0)
        gate_ok, gate_reason, gate_telemetry = await evaluate_macro_intermarket_gate(
            symbol=symbol,
            strategy_id=self.strategy_id,
            as_of=utc_now,
            macro_data=get_macro_data_port(session),
            vix_max=float(vix_max) if vix_max is not None else None,
            spx_close=spx_close_last,
            spx_sma50=spx_sma50,
            require_spx_above_sma50=True,
            check_earnings_blackout=bool(self.cfg.get("check_earnings_blackout", True)),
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
        hold_days = int(self.cfg.get("max_hold_trading_days", self.max_hold_trading_days))
        profit_lock_atr = float(self.cfg.get("profit_lock_atr_mult", 2.0))
        confidence = round(min(0.95, 0.72 + max(0.0, (rsi_entry_max - rsi2) / max(rsi_entry_max, 1.0)) * 0.20), 4)

        return EdgeSignal(
            strategy_id=self.strategy_id,
            symbol=symbol,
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
                f"S1 Connors RSI(2)={rsi2:.1f}<={rsi_entry_max:.0f}, Close {prev_close:.2f}>SMA150 {sma150:.2f}, "
                f"US500 {spx_close_last:.1f}>SMA50 {spx_sma50:.1f}"
            ),
            tags=["mean_reversion", "equity_cfd", "d1_connors_rsi2"],
            meta={
                "slot_decay_eligible": True,
                "trend_aligned_pullback": True,
                "macro_gate_exempt": True,
                "intermarket_macro_gate_passed": True,
                "macro_gate_telemetry": gate_telemetry,
                "pretrade_profile": "equity_d1_mr",
                "atr": round(atr14, 4),
                "rsi2": round(rsi2, 2),
                "sharpe_mom_60d": sharpe_mom_60d,
                "ranking_score": (
                    round(atr14 / prev_close, 6) if self.cfg.get("ranking_mode") == "atr_pct" else sharpe_mom_60d
                ),
                "trailing_override": {
                    "mode": "equity_sma5_d1",
                    "max_hold_trading_days": hold_days,
                    "profit_lock_atr_mult": profit_lock_atr,
                    "entry_atr": round(atr14, 6),
                    "skip_trade_plan": True,
                    "exempt_friday_close": True,
                    "exempt_usd_news_close": True,
                },
            },
        )
