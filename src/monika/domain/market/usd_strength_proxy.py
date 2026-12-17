from __future__ import annotations

import logging
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any, Dict, Optional

from monika.domain.entities.payload_contracts import UsdStrengthProxyResult

logger = logging.getLogger(__name__)

# Bobot ICE DXY asli: EUR 57.6%, JPY 13.6%, GBP 11.9%, CAD 9.1%, SEK 4.2%, CHF 3.6%.
# CAD/SEK/CHF tidak tersedia di asset_universe sistem ini, sehingga bobot
# dinormalisasi ulang hanya atas EUR+JPY+GBP (~83% dari bobot DXY asli).
_DXY_PROXY_WEIGHTS = {"EURUSD": 0.686, "USDJPY": 0.162, "GBPUSD": 0.152}
# EURUSD/GBPUSD: USD adalah QUOTE currency -> pair naik = USD LEMAH (invert).
# USDJPY: USD adalah BASE currency -> pair naik = USD KUAT (tidak di-invert).
_DXY_PROXY_INVERT = {"EURUSD": True, "GBPUSD": True, "USDJPY": False}


def _parse_bar_timestamp(bar: Mapping[str, Any]) -> Optional[datetime]:
    """Parse bar timestamp (`time` or `timestamp`) as UTC-aware datetime if present."""
    raw = bar.get("time") if bar.get("time") is not None else bar.get("timestamp")
    if isinstance(raw, datetime):
        return raw.astimezone(UTC) if raw.tzinfo is not None else raw.replace(tzinfo=UTC)
    if isinstance(raw, str) and raw.strip():
        try:
            dt = datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
            return dt.astimezone(UTC) if dt.tzinfo is not None else dt.replace(tzinfo=UTC)
        except ValueError:
            return None
    return None


async def _get_pct_change(
    session: Any,
    symbol: str,
    timeframe: str,
    lookback_bars: int,
    as_of: Optional[datetime] = None,
) -> float | None:
    try:
        from monika.core.primitives import clock
        from monika.core.validation.market_calendar import is_forex_market_closed, is_market_reopen_window
        from monika.domain.ports import get_default_risk_data_provider

        provider = get_default_risk_data_provider(session=session)
        if provider:
            bars = await provider.get_recent_price_bars(
                symbol=symbol, timeframe=timeframe, limit=lookback_bars, session=session, as_of=as_of
            )
            if bars and len(bars) >= 2:
                latest_dt = _parse_bar_timestamp(bars[-1])
                if latest_dt is not None:
                    ref_now = (
                        (as_of.astimezone(UTC) if as_of.tzinfo is not None else as_of.replace(tzinfo=UTC))
                        if as_of is not None
                        else clock.now()
                    )
                    max_age_h = 72.0 if (is_forex_market_closed(ref_now) or is_market_reopen_window(ref_now)) else 24.0
                    age_h = (ref_now - latest_dt).total_seconds() / 3600.0
                    if age_h > max_age_h:
                        logger.debug(
                            f"USD strength proxy: ignoring stale {symbol}/{timeframe} bars "
                            f"(age={age_h:.1f}h > {max_age_h:.0f}h)."
                        )
                        return None
                recent = float(bars[-1].get("close", 0))
                old = float(bars[0].get("close", 0))
                if old > 0:
                    return (recent - old) / old * 100
    except Exception as exc:
        logger.debug("USD strength proxy bar query failed for %s: %s", symbol, exc)
    return None


async def compute_usd_strength_proxy(
    session: Any = None,
    lookback_bars: int = 20,
    timeframe: str = "H4",
    as_of: Optional[datetime] = None,
) -> UsdStrengthProxyResult:
    """
    Menghitung proxy kekuatan USD dari basket EURUSD/GBPUSD/USDJPY pada
    resolusi H4/H1 (sesuai `timeframe` yang diminta caller), karena tabel
    DXYData di sistem ini hanya diperbarui pada resolusi HARIAN (feed
    yfinance D1) sehingga terlalu basi untuk penilaian priced-in/momentum
    intraday di Stage 1 dan Stage 2.
    """
    try:
        weighted_change = 0.0
        total_weight_used = 0.0
        components: Dict[str, float] = {}
        for symbol, weight in _DXY_PROXY_WEIGHTS.items():
            pct = await _get_pct_change(session, symbol, timeframe, lookback_bars, as_of=as_of)
            if pct is None:
                continue
            signed_pct = -pct if _DXY_PROXY_INVERT[symbol] else pct
            weighted_change += signed_pct * weight
            total_weight_used += weight
            components[symbol] = round(pct, 4)
        if total_weight_used >= 0.5:
            normalized_change = weighted_change / total_weight_used
            direction = "strengthening" if normalized_change > 0 else "weakening" if normalized_change < 0 else "flat"
            return {
                "weighted_usd_change_pct": round(normalized_change, 4),
                "direction": direction,
                "method": "basket_proxy",
                "timeframe": timeframe,
                "lookback_bars": lookback_bars,
                "components_pct_change": components,
                "basket_weight_coverage": round(total_weight_used, 3),
            }
        logger.warning(
            f"USD strength proxy: cakupan basket intraday tidak cukup (coverage={total_weight_used:.2f}), fallback ke DXYData harian."
        )
    except Exception as e:
        logger.error(f"Error menghitung basket USD strength proxy: {e}. Fallback ke DXYData harian.")

    if session is None:
        return {
            "weighted_usd_change_pct": 0.0,
            "direction": "flat",
            "method": "dxy_daily_fallback_no_session",
        }

    try:
        from monika.domain.ports import get_default_risk_data_provider

        provider = get_default_risk_data_provider(session=session)
        if provider is None:
            return {
                "weighted_usd_change_pct": 0.0,
                "direction": "flat",
                "method": "dxy_daily_fallback_no_provider",
            }
        points = await provider.get_series_points(
            symbol="DXY",
            end_time=as_of,
            limit=lookback_bars,
            descending=True,
            series_kind="dxy",
            session=session,
        )
        if not points or len(points) < 2:
            return {
                "weighted_usd_change_pct": 0.0,
                "direction": "flat",
                "method": "dxy_daily_fallback_insufficient_data",
            }
        recent = float(points[0][1])
        old = float(points[-1][1])
        change = (recent - old) / old * 100 if old else 0.0
        return {
            "weighted_usd_change_pct": round(change, 4),
            "direction": "strengthening" if change > 0 else "weakening",
            "method": "dxy_daily_fallback",
        }
    except Exception as e:
        logger.error(f"Error menghitung DXY daily fallback: {e}")
        return {"error": str(e), "weighted_usd_change_pct": 0.0, "direction": "unknown", "method": "error"}
