"""E5 FX Yield-Carry JPY D1 Trend Strategy across 7 JPY pairs using date-aligned US10Y-JP10Y & VIX brake."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date, datetime, timedelta, timezone
import inspect
import logging
import math
from typing import Any, Optional

import numpy as np

from monika.application.analysis.strategies.base_strategy import EdgeSignal, EdgeStrategy
from monika.application.analysis.strategies.registry import StrategyRegistry
from monika.core.container import resolve_port
import monika.core.primitives.clock as clock
from monika.domain.market.instrument_identity import canonical_symbol
from monika.domain.ports.macro_data_port import get_macro_data_port
from monika.domain.ports.tool_market_store_port import ToolMarketStorePort

logger = logging.getLogger("TradingAgent.FxYieldCarryJpy")

JPY_CARRY_SYMBOLS: frozenset[str] = frozenset({"USDJPY", "EURJPY", "GBPJPY", "AUDJPY", "CADJPY", "CHFJPY", "NZDJPY"})
_JP_MAX_STALE_DAYS = 14
_MIN_ALIGNED_SPREAD_DATES = 35
_MAX_VIX_STALE_DAYS = 7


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


def _parse_finite_float(raw: Any) -> float | None:
    if raw is None or isinstance(raw, bool):
        return None
    try:
        fv = float(raw)
    except TypeError, ValueError:
        return None
    return fv if math.isfinite(fv) else None


def _extract_date_value_map(rows: Any, *, value_key: str = "yield_percent") -> dict[date, float]:
    out: dict[date, float] = {}
    for row in rows or ():
        if isinstance(row, Mapping):
            nd = _normalize_yield_date(row.get("date"))
            fv = _parse_finite_float(row.get(value_key))
        else:
            nd = _normalize_yield_date(getattr(row, "date", None))
            fv = _parse_finite_float(getattr(row, value_key, None))
        if nd is None or nd in out or fv is None:
            continue
        out[nd] = fv
    return out


async def _load_jp10y_by_date(macro_port: Any, session: Any, utc_now: datetime) -> dict[date, float]:
    """Load JP_10Y yields via optional macro_port method or ToolMarketStorePort; empty dict on fallback."""
    get_bond = getattr(macro_port, "get_bond_yields", None)
    if callable(get_bond):
        try:
            raw_res = get_bond(country_tenor="JP_10Y", limit=120, as_of=utc_now)
            rows = await raw_res if inspect.isawaitable(raw_res) else raw_res
            return _extract_date_value_map(rows, value_key="yield_percent")
        except Exception as exc:
            logger.debug("E5 JP_10Y lookup via macro_port.get_bond_yields failed: %s", exc)
            return {}
    if session is None:
        return {}
    try:
        store = resolve_port("tool_market_store", ToolMarketStorePort)
        rows = await store.list_bond_yields(
            country_tenor="JP_10Y",
            until=utc_now,
            since=utc_now - timedelta(days=120),
            limit=120,
            tx=session,
        )
        return _extract_date_value_map(rows, value_key="yield_percent")
    except Exception as exc:
        logger.debug("E5 JP_10Y lookup via ToolMarketStorePort skipped: %s", exc)
        return {}


def _align_us_minus_jp_spread(us_by_date: dict[date, float], jp_by_date: dict[date, float]) -> list[float]:
    """Strictly date-align US10Y - JP10Y with forward-fill staleness <= 14 days."""
    if not jp_by_date:
        return []
    jp_dates = sorted(jp_by_date.keys())
    jp_idx = 0
    spreads: list[float] = []
    for us_d in sorted(us_by_date.keys()):
        while jp_idx + 1 < len(jp_dates) and jp_dates[jp_idx + 1] <= us_d:
            jp_idx += 1
        cand_d = jp_dates[jp_idx]
        if cand_d <= us_d and (us_d - cand_d).days <= _JP_MAX_STALE_DAYS:
            spreads.append(us_by_date[us_d] - jp_by_date[cand_d])
    return spreads


async def _load_causal_vix_metrics(macro_port: Any, utc_now: datetime) -> tuple[bool, float, float, str]:
    """Return `(ok, vix_last, vix_5d_chg, reason)` from newest-first VIX series (fail-closed)."""
    try:
        raw_vix = await macro_port.get_vix_series(limit=10, as_of=utc_now)
    except AttributeError:
        return False, 0.0, 0.0, "VIX series unavailable on MacroDataPort (fail-closed)"
    dated_vals: list[tuple[date | None, float]] = []
    for row in raw_vix or ():
        if not isinstance(row, Mapping):
            continue
        fv = _parse_finite_float(row.get("close"))
        if fv is None or fv <= 0.0:
            continue
        dated_vals.append((_normalize_yield_date(row.get("date") or row.get("record_date")), fv))
    if not dated_vals:
        return False, 0.0, 0.0, "VIX series empty or non-finite (fail-closed)"
    # Normalize newest-first when both boundary dates are present
    if len(dated_vals) >= 2 and dated_vals[0][0] is not None and dated_vals[-1][0] is not None:
        if dated_vals[0][0] < dated_vals[-1][0]:
            dated_vals.reverse()
    latest_d = dated_vals[0][0]
    if latest_d is not None:
        age = (utc_now.date() - latest_d).days
        if age < 0 or age > _MAX_VIX_STALE_DAYS:
            return False, 0.0, 0.0, f"Stale or future VIX date {latest_d} (age={age}d)"
    vix_last = dated_vals[0][1]
    if len(dated_vals) >= 6:
        vix_ref = dated_vals[5][1]
        vix_5d_chg = (vix_last / vix_ref) - 1.0
    else:
        return False, 0.0, 0.0, f"Insufficient VIX history for 5d change ({len(dated_vals)} < 6)"
    return True, vix_last, vix_5d_chg, "ok"


@StrategyRegistry.register
class FxYieldCarryJpyStrategy(EdgeStrategy):
    """Causal D1 US10Y-JP10Y yield-spread slope + VIX carry-unwind brake across 7 JPY crosses."""

    strategy_id: str = "fx_yield_carry_jpy"
    applicable_symbols: set[str] = set(JPY_CARRY_SYMBOLS)
    compatible_regimes: set[str] = {"ALL"}
    factor_family: str = "fx_carry_macro"
    entry_timeframe: str = "D1"
    min_sample_size: int = 30

    def __init__(self, settings: Optional[dict[str, Any]] = None, *args: Any, **kwargs: Any) -> None:
        super().__init__(settings or {}, *args, **kwargs)
        self.atr_sl_mult: float = float(self.cfg.get("atr_sl_mult", 2.0))
        self.atr_tp_mult: float = float(self.cfg.get("atr_tp_mult", 4.5))
        self.trail_mult: float = float(self.cfg.get("trail_mult", 2.4))
        self.trail_trigger_r: float = float(self.cfg.get("trail_trigger_r", 1.6))
        self.max_hold_trading_days: int = int(self.cfg.get("max_hold_trading_days", 30))
        self.require_vix_filter: bool = bool(self.cfg.get("require_vix_filter", True))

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
        seen_dates = _extract_date_value_map(raw_yields, value_key="yield_percent")
        if len(seen_dates) < 45:
            return self._invalid(symbol, f"Insufficient unique US10Y yield dates ({len(seen_dates)} < 45)")
        ordered_dates = sorted(seen_dates.keys())
        latest_date = ordered_dates[-1]
        age_days = (utc_now.date() - latest_date).days
        if age_days < 0 or age_days > 7:
            return self._invalid(symbol, f"Stale or future US10Y yield date {latest_date} (age={age_days}d)")

        jp_by_date = await _load_jp10y_by_date(macro_port, session, utc_now)
        aligned_spreads = _align_us_minus_jp_spread(seen_dates, jp_by_date)
        if len(aligned_spreads) >= _MIN_ALIGNED_SPREAD_DATES:
            spread_arr = np.array(aligned_spreads, dtype=float)
            lookback = min(40, len(spread_arr))
            y_chg = float(spread_arr[-1] - np.mean(spread_arr[-lookback:]))
            yield_basis = "us10y_minus_jp10y"
        else:
            us10y = np.array([seen_dates[d] for d in ordered_dates], dtype=float)
            y_chg = float(us10y[-1] - np.mean(us10y[-40:]))
            yield_basis = "us10y_fallback"

        vix_val = 0.0
        vix_5d_chg = 0.0
        if self.require_vix_filter:
            vix_ok, vix_val, vix_5d_chg, vix_reason = await _load_causal_vix_metrics(macro_port, utc_now)
            if not vix_ok:
                return self._invalid(symbol, vix_reason)

        bars = await self.get_historical_candles(session, symbol, "D1", 80, as_of=utc_now, closed_only=True)
        if len(bars) < 65:
            return self._invalid(symbol, f"Insufficient closed D1 bars ({len(bars)} < 65)")

        closes = np.array([float(b.close) for b in bars], dtype=float)
        if not np.all(np.isfinite(closes[-61:])) or np.any(closes[-61:] <= 0.0):
            return self._invalid(symbol, "Non-positive or non-finite D1 close")

        rets = np.diff(closes[-61:]) / closes[-61:-1]
        vol60 = max(0.05, float(np.std(rets, ddof=1)) * math.sqrt(252.0))
        mom = float((closes[-1] / np.mean(closes[-60:]) - 1.0) / (vol60 / 2.0))

        buy_ok = y_chg > 0.0 and mom > 0.25 and (not self.require_vix_filter or (vix_val < 20.0 and vix_5d_chg < 0.12))
        sell_ok = y_chg < -0.05 and mom < -0.45 and (not self.require_vix_filter or vix_val >= 24.0)
        if buy_ok:
            direction = "buy"
            regime_tag = "carry_risk_on"
        elif sell_ok:
            direction = "sell"
            regime_tag = "carry_unwind_crisis"
        else:
            return self._invalid(
                symbol,
                f"No carry-momentum/VIX alignment (y_chg={y_chg:+.3f}, mom={mom:+.3f}, "
                f"vix={vix_val:.2f}, vix_5d_chg={vix_5d_chg:+.3f})",
            )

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
            rationale=(
                f"E5 FX Yield Carry JPY {direction.upper()} ({yield_basis}, "
                f"y_chg={y_chg:+.3f}, mom={mom:+.3f}, vix={vix_val:.1f})"
            ),
            tags=["fx_carry", "d1_yield_carry"],
            meta={
                "pretrade_profile": "cta_d1_trend",
                "macro_gate_exempt": True,
                "regime": regime_tag,
                "yield_basis": yield_basis,
                "aligned_spread_dates": len(aligned_spreads),
                "ranking_score": round(abs(mom), 6),
                "atr": round(atr14, 5),
                "us10y_slope": round(y_chg, 4),
                "mom_score": round(mom, 4),
                "vix": round(vix_val, 3),
                "vix_5d_chg": round(vix_5d_chg, 4),
                "trailing_override": {
                    "mode": "d1_atr_trail",
                    "trail_mult": self.trail_mult,
                    "trail_trigger_r": self.trail_trigger_r,
                    "allow_breakeven": False,
                    "max_hold_trading_days": self.max_hold_trading_days,
                    "skip_trade_plan": True,
                    "exempt_friday_close": True,
                    "exempt_news_close": True,
                },
            },
        )


__all__ = ["FxYieldCarryJpyStrategy", "JPY_CARRY_SYMBOLS"]
