# ==============================================================================
# File: data_sources/dxy_yfinance.py
# ==============================================================================

"""
DXY (US Dollar Index) Fetcher using yfinance.
The US Dollar Index tracks the relative performance of USD against major trade partner currencies.
"""

import asyncio
import logging
import math
from datetime import datetime, timezone
from typing import Optional

import numpy as np
import pandas as pd
import yfinance as yf
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from monika.infrastructure.llm.rate_limiting.http_retry import fetch_with_retry
from monika.infrastructure.database.models import DXYData

logger = logging.getLogger("TradingAgent.DXY")

DXY_TICKER = "DX-Y.NYB"
YAHOO_CHART_URLS = [
    "https://query1.finance.yahoo.com/v8/finance/chart/{ticker}",
    "https://query2.finance.yahoo.com/v8/finance/chart/{ticker}",
]


def _extract_float(val: object) -> Optional[float]:
    if val is None:
        return None
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        f = float(val)
        return f if (math.isfinite(f) and f > 0.0) else None
    if isinstance(val, str):
        try:
            f = float(val.strip())
            return f if (math.isfinite(f) and f > 0.0) else None
        except ValueError:
            return None
    if isinstance(val, pd.Series):
        if len(val) > 0:
            first: object = val.iloc[0]
            return _extract_float(first)
        return None
    if isinstance(val, np.ndarray):
        if val.size > 0:
            first_arr: object = val.reshape(-1)[0]
            return _extract_float(first_arr)
        return None
    try:
        f = float(str(val))
        return f if (math.isfinite(f) and f > 0.0) else None
    except ValueError, TypeError:
        return None


class DXYFetcher:
    """Fetches US Dollar Index (DXY) settlement series using a resilient multi-tier pipeline."""

    def __init__(self, session: AsyncSession, ticker: str = DXY_TICKER):
        self.session = session
        self.ticker = ticker

    async def fetch(self, period: str = "10d") -> int:
        """
        Mengunduh data DXY terbaru dan menyimpannya ke DB menggunakan multi-tier pipeline:
          Tier 1: Direct Async Yahoo Finance Chart API (Fast & Pure Async)
          Tier 2: Hardened yfinance download in worker thread with strict socket timeout
        """
        logger.info(f"Fetching DXY data (multi-tier resilient) for period={period}...")

        # Tier 1: Direct Async Yahoo Finance Chart API (Fast & Pure Async)
        df = await self._fetch_yahoo_direct(period)

        # Tier 2: Hardened yfinance in ThreadPool with strict socket timeout
        if df is None or df.empty:
            logger.info("Tier 1 (Yahoo Direct) unavailable. Falling back to Tier 2 (yfinance thread)...")
            df = await self._fetch_yfinance(period)

        if df is None or df.empty:
            logger.warning("All DXY data fetch tiers failed. Data feed unchanged.")
            return 0

        saved = await self._save(df)
        logger.info(f"DXY fetch complete. {saved} new records saved.")
        return saved

    async def _fetch_yahoo_direct(self, period: str = "10d") -> Optional[pd.DataFrame]:
        """Tier 1: Direct async request to Yahoo Finance chart v8 endpoint."""
        range_map = {
            "1d": "1d",
            "5d": "5d",
            "10d": "10d",
            "15d": "15d",
            "1mo": "1mo",
            "3mo": "3mo",
            "6mo": "6mo",
            "1y": "1y",
            "2y": "2y",
            "5y": "5y",
        }
        range_param = range_map.get(period, "1mo")
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "en-US,en;q=0.9",
        }

        for base_url in YAHOO_CHART_URLS:
            url = f"{base_url.format(ticker=self.ticker)}?interval=1d&range={range_param}"
            try:
                res = await fetch_with_retry(
                    url,
                    headers=headers,
                    timeout=12,
                    max_retries=2,
                    base_delay=0.5,
                    response_type="json",
                )
                if not res or not isinstance(res, dict):
                    continue
                chart = res.get("chart", {})
                results = chart.get("result")
                if not results or not isinstance(results, list):
                    continue
                result_data = results[0]
                timestamps = result_data.get("timestamp", [])
                indicators = result_data.get("indicators", {}).get("quote", [{}])[0]
                closes = indicators.get("close", [])
                if not timestamps or not closes:
                    continue

                records = []
                for ts, close_val in zip(timestamps, closes):
                    if close_val is not None:
                        records.append(
                            {
                                "Date": pd.to_datetime(ts, unit="s", utc=True),
                                "Close": float(close_val),
                            }
                        )
                if not records:
                    continue
                df = pd.DataFrame(records)
                df.set_index("Date", inplace=True)
                return df
            except Exception as e:
                logger.warning(f"DXY Tier 1 (Yahoo Direct) failed on {url}: {e}")
                continue

        return None

    async def _fetch_yfinance(self, period: str = "10d") -> Optional[pd.DataFrame]:
        """Tier 2: Hardened yfinance download in worker thread with strict socket timeout."""
        try:
            return await asyncio.wait_for(
                asyncio.to_thread(self._download, period),
                timeout=10.0,
            )
        except asyncio.TimeoutError:
            logger.warning("DXY Tier 2 (yfinance) thread timed out after 10.0s")
            return None
        except Exception as e:
            logger.warning(f"DXY Tier 2 (yfinance) failed: {e}")
            return None

    def _download(self, period: str) -> Optional[pd.DataFrame]:
        """Unduhan yfinance synchronous (legacy/fallback kompatibel)."""
        res = yf.download(
            self.ticker,
            period=period,
            progress=False,
            auto_adjust=True,
            timeout=8,
        )
        return res if isinstance(res, pd.DataFrame) else None

    async def _save(self, df: pd.DataFrame) -> int:
        """Menyimpan data DXY ke database."""
        from monika.infrastructure.database.models import DXYData

        if isinstance(df.columns, pd.MultiIndex):
            df.columns = df.columns.get_level_values(0)

        saved = 0
        candidates = []
        close_col = next((c for c in ["Close", "Adj Close", "close"] if c in df.columns), None)
        if close_col is not None:
            close_vals = df[close_col].to_numpy()
            indices = df.index
            for idx, raw_val in zip(indices, close_vals):
                close_val = _extract_float(raw_val)
                if close_val is None:
                    continue
                if isinstance(idx, (pd.Timestamp, datetime)):
                    record_dt = datetime(idx.year, idx.month, idx.day, tzinfo=timezone.utc)
                else:
                    ts = pd.Timestamp(str(idx))
                    record_dt = datetime(int(ts.year), int(ts.month), int(ts.day), tzinfo=timezone.utc)
                candidates.append((record_dt, close_val))

        if candidates:
            all_dates = [c[0] for c in candidates]
            existing_res = await self.session.execute(select(DXYData).where(DXYData.date.in_(all_dates)))
            existing_by_date: dict[datetime, Optional[DXYData]] = {}
            if hasattr(existing_res, "scalars"):
                sc = existing_res.scalars()
                vals = sc.all() if hasattr(sc, "all") else []
                if isinstance(vals, (list, tuple, set)):
                    for item in vals:
                        if isinstance(item, datetime):
                            dt = item.astimezone(timezone.utc) if item.tzinfo else item.replace(tzinfo=timezone.utc)
                            existing_by_date[dt] = None
                        elif isinstance(getattr(item, "date", None), datetime):
                            raw_dt = item.date
                            dt = (
                                raw_dt.astimezone(timezone.utc)
                                if raw_dt.tzinfo
                                else raw_dt.replace(tzinfo=timezone.utc)
                            )
                            existing_by_date[dt] = item

            seen_in_batch: set[datetime] = set()
            for record_dt, close_val in candidates:
                norm_dt = (
                    record_dt.astimezone(timezone.utc) if record_dt.tzinfo else record_dt.replace(tzinfo=timezone.utc)
                )
                if norm_dt in seen_in_batch:
                    continue
                seen_in_batch.add(norm_dt)
                if norm_dt in existing_by_date:
                    existing_row = existing_by_date[norm_dt]
                    if existing_row is not None and abs(float(existing_row.close) - close_val) > 1e-9:
                        existing_row.close = close_val
                        saved += 1
                    continue
                self.session.add(DXYData(date=norm_dt, close=close_val))
                saved += 1

        if saved:
            from monika.infrastructure.database.safe_ops import safe_commit

            ok = await safe_commit(self.session, label="DXYData")
            if not ok:
                return 0
        return saved

    async def get_latest(self) -> Optional[dict]:
        """
        Mengembalikan record DXY paling baru dari database.

        Returns:
            Dict dengan kunci 'date' dan 'close', atau None jika data kosong.
        """
        result = await self.session.execute(select(DXYData).order_by(DXYData.date.desc()).limit(1))
        row = result.scalar_one_or_none()
        if row is None:
            return None
        return {"date": row.date, "close": row.close}
