# ==============================================================================
# File: services/market_data_service.py
# ==============================================================================

"""
Market Data Application Service.
Provides uniform access to symbol quotes, ticks, and liquidity status
abstracted from MT5 client or historical data providers, with automatic
cascade across MT5, Database cache, and Yahoo Finance.
"""

import asyncio
import atexit
from concurrent.futures import ThreadPoolExecutor
import logging
import math
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd

import monika.core.primitives.clock as clock
from monika.core.container import ServiceContainer, get_container, resolve_port
from monika.domain.market.instrument_identity import (
    EQUITY_YAHOO_TICKER_MAP,
    is_equity_cfd_symbol,
    resolve_instrument_identity,
    strip_broker_affixes,
    to_yfinance_equity_ticker,
)
from monika.domain.ports.service_market_store_port import ServiceMarketStorePort
from monika.domain.risk.position_sizing import get_instrument_spec

logger = logging.getLogger("TradingAgent.Services.MarketData")

_YF_EXECUTOR: Optional[ThreadPoolExecutor] = None


def _get_yf_executor() -> ThreadPoolExecutor:
    global _YF_EXECUTOR
    if _YF_EXECUTOR is None:
        _YF_EXECUTOR = ThreadPoolExecutor(max_workers=4, thread_name_prefix="mkt_yf")
    return _YF_EXECUTOR


def _shutdown_yf_executor() -> None:
    global _YF_EXECUTOR
    if _YF_EXECUTOR is not None:
        _YF_EXECUTOR.shutdown(wait=False)
        _YF_EXECUTOR = None


atexit.register(_shutdown_yf_executor)


def _extract_float(val: object, default: float = 0.0) -> float:
    if val is None:
        return default
    if isinstance(val, (int, float)):
        f = float(val)
        return default if not math.isfinite(f) else f
    if isinstance(val, str):
        try:
            f = float(val.strip())
            return default if not math.isfinite(f) else f
        except ValueError:
            return default
    if isinstance(val, pd.Series):
        if len(val) > 0:
            first: object = val.iloc[0]
            return _extract_float(first, default)
        return default
    if isinstance(val, np.ndarray):
        if val.size > 0:
            first_arr: object = val.reshape(-1)[0]
            return _extract_float(first_arr, default)
        return default
    try:
        f = float(str(val))
        return default if not math.isfinite(f) else f
    except ValueError, TypeError:
        return default


_NON_EQUITY_YFINANCE_MAP: Dict[str, str] = {
    "XAUUSD": "GC=F",
    "XAGUSD": "SI=F",
    "XTIUSD": "CL=F",
    "XBRUSD": "BZ=F",
    "USTEC": "^IXIC",
    "US30": "^DJI",
    "US500": "^GSPC",
    "JP225": "^N225",
    "DE30": "^GDAXI",
    "UK100": "^FTSE",
    "EU50": "^STOXX50E",
    "FR40": "^FCHI",
    "AU200": "^AXJO",
    "HK50": "^HSI",
    "USDIDR": "IDR=X",
}


def _to_yfinance_symbol(symbol: str) -> str:
    raw = symbol.strip().upper()
    no_slash = raw.replace("/", "")
    if no_slash.endswith(".JK") or "^" in no_slash or "=" in no_slash:
        return no_slash
    stripped = strip_broker_affixes(raw)
    if stripped in EQUITY_YAHOO_TICKER_MAP or is_equity_cfd_symbol(raw):
        return to_yfinance_equity_ticker(raw)
    ident = resolve_instrument_identity(raw)
    canon = ident.canonical_symbol
    if canon in _NON_EQUITY_YFINANCE_MAP:
        return _NON_EQUITY_YFINANCE_MAP[canon]
    if ident.asset_class == "CRYPTO":
        return f"{ident.base_currency}-{ident.quote_currency}"
    if ident.asset_class == "FOREX":
        return f"{canon}=X"
    return no_slash


def _tf_to_yfinance_interval(tf: str) -> str:
    tf_upper = tf.upper()
    mapping = {
        "M1": "1m",
        "M5": "5m",
        "M15": "15m",
        "M30": "30m",
        "H1": "1h",
        "H4": "1h",
        "D1": "1d",
        "W1": "1wk",
        "MN1": "1mo",
    }
    return mapping.get(tf_upper, "1h")


class MarketDataService:
    """Service providing unified quote and market data access."""

    @staticmethod
    def get_latest_quote(
        symbol: str,
        container: Optional[ServiceContainer] = None,
    ) -> Optional[Dict[str, Any]]:
        """Fetch current bid/ask quote for a symbol."""
        c = container or get_container()
        mt5_client = c.get("mt5_client")
        if not mt5_client:
            return None

        sym = symbol.upper()
        try:
            if hasattr(mt5_client, "get_quote"):
                return mt5_client.get_quote(sym)
            elif hasattr(mt5_client, "get_symbol_info_tick"):
                tick = mt5_client.get_symbol_info_tick(sym)
                if tick:
                    spec = get_instrument_spec(sym)
                    digits = spec.digits if spec and spec.digits >= 0 else 5
                    return {
                        "symbol": sym,
                        "bid": getattr(tick, "bid", 0.0),
                        "ask": getattr(tick, "ask", 0.0),
                        "spread": round((getattr(tick, "ask", 0.0) - getattr(tick, "bid", 0.0)), digits),
                    }
        except Exception as e:
            logger.debug(f"[MarketDataService] Quote fetch note for {sym}: {e}")
        return None

    @classmethod
    async def ensure_bars(
        cls,
        symbol: str,
        timeframe: str = "H1",
        count: int = 100,
        session: Optional[object] = None,
        container: Optional[ServiceContainer] = None,
        as_of: Optional[datetime] = None,
    ) -> List[Dict[str, Any]]:
        """
        Unified bar fetcher with cascade:
        1. MT5 client get_rates
        2. Database PriceOHLCV cache
        3. Yahoo Finance (yfinance) on-demand fallback (stocks, foreign pairs, unlisted instruments)
        """
        sym = symbol.strip().upper().replace("/", "")
        c = container or get_container()
        mt5_client = c.get("mt5_client")

        # 1. Try MT5 (fail closed if broker client explicitly reports disconnected/offline)
        broker_disconnected = False
        if mt5_client is not None:
            if getattr(mt5_client, "connected", True) is False:
                broker_disconnected = True
            else:
                try:
                    rates = await mt5_client.get_rates(symbol=sym, timeframe=timeframe, count=count)
                    if rates and len(rates) > 0:
                        return rates
                except Exception as e:
                    logger.debug(f"[MarketDataService] MT5 fetch failed for {sym}: {e}")

        # 2. Try Database Cache
        if session:
            try:
                eff_now = as_of or clock.now()
                store = resolve_port("service_market_store", ServiceMarketStorePort)
                rows = await store.list_ohlcv_bars(sym, timeframe, limit=count, as_of=eff_now, tx=session)
                if rows and len(rows) >= min(count, 30):
                    return [
                        {
                            "time": ts.isoformat() if isinstance((ts := r["timestamp"]), datetime) else str(ts),
                            "open": _extract_float(r["open"]),
                            "high": _extract_float(r["high"]),
                            "low": _extract_float(r["low"]),
                            "close": _extract_float(r["close"]),
                            "volume": _extract_float(r["volume"]),
                            "tick_volume": _extract_float(r["volume"]),
                        }
                        for r in rows
                    ]
            except Exception as db_err:
                logger.debug(f"[MarketDataService] DB fetch failed for {sym}: {db_err}")

        # Fail-Closed: Never silently fall back to delayed external yfinance quotes when broker is explicitly offline
        if broker_disconnected:
            logger.warning(
                f"[MarketDataService] Broker explicitly disconnected for {sym} and DB cache empty; failing closed (no yfinance fallback)."
            )
            return []

        # 3. Try yfinance fallback (runs in executor to avoid blocking event loop)
        try:
            import pandas as pd
            import yfinance as yf

            yf_symbol = _to_yfinance_symbol(sym)
            interval = _tf_to_yfinance_interval(timeframe)
            period = "1mo" if interval in ("1m", "5m", "15m", "30m", "1h") else "1y"

            def _fetch_yf():
                ticker = yf.Ticker(yf_symbol)
                df = ticker.history(period=period, interval=interval)
                return df

            loop = asyncio.get_running_loop()
            df = await asyncio.wait_for(loop.run_in_executor(_get_yf_executor(), _fetch_yf), timeout=15.0)

            if df is not None and not df.empty:
                if as_of is not None:
                    try:
                        eff_cutoff = pd.Timestamp(as_of)
                        if getattr(df.index, "tz", None) is not None and eff_cutoff.tz is None:
                            eff_cutoff = eff_cutoff.tz_localize("UTC")
                        elif getattr(df.index, "tz", None) is None and eff_cutoff.tz is not None:
                            eff_cutoff = eff_cutoff.tz_localize(None)
                        df = df[df.index <= eff_cutoff]
                    except Exception as cutoff_err:
                        logger.warning(
                            f"[MarketDataService] Failed to apply as_of={as_of} cutoff for {sym}: {cutoff_err}"
                        )
                        return []
                df = df.tail(count)
                bars = []
                for row in df.itertuples():
                    ts_dt = pd.Timestamp(str(row[0])).to_pydatetime()
                    assert isinstance(ts_dt, datetime)
                    if ts_dt.tzinfo is not None:
                        ts_dt = ts_dt.astimezone(timezone.utc)
                    else:
                        ts_dt = ts_dt.replace(tzinfo=timezone.utc)
                    vol = _extract_float(getattr(row, "Volume", 0.0))
                    bars.append(
                        {
                            "time": ts_dt.isoformat(),
                            "open": _extract_float(getattr(row, "Open", 0.0)),
                            "high": _extract_float(getattr(row, "High", 0.0)),
                            "low": _extract_float(getattr(row, "Low", 0.0)),
                            "close": _extract_float(getattr(row, "Close", 0.0)),
                            "volume": vol,
                            "tick_volume": vol,
                        }
                    )
                return bars
        except Exception as yf_err:
            logger.debug(f"[MarketDataService] yfinance fetch failed for {sym}: {yf_err}")

        return []
