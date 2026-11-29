"""Cross-asset daily macro fetcher via Yahoo Finance Chart v8 into MacroLiquidityCreditMetric.

Persists ``YAHOO_VIX3M``, ``YAHOO_VVIX``, ``YAHOO_TLT``, ``YAHOO_SPY``, ``YAHOO_HYG``,
and ``YAHOO_SMH`` without any direct ``yfinance`` dependency or new DB tables.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
import logging
import math
from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from monika.infrastructure.data_ingestion.sources._yahoo_chart import (
    chart_result_to_close_records,
    fetch_yahoo_chart_result,
)
from monika.infrastructure.database.models import MacroLiquidityCreditMetric
from monika.infrastructure.database.safe_ops import safe_commit

logger = logging.getLogger("TradingAgent.CrossAssetMacro")

CROSS_ASSET_YAHOO_SERIES: dict[str, tuple[str, str]] = {
    "^VIX3M": ("YAHOO_VIX3M", "INDEX"),
    "^VVIX": ("YAHOO_VVIX", "INDEX"),
    "TLT": ("YAHOO_TLT", "USD"),
    "SPY": ("YAHOO_SPY", "USD"),
    "HYG": ("YAHOO_HYG", "USD"),
    "SMH": ("YAHOO_SMH", "USD"),
}


class CrossAssetMacroFetcher:
    """Async fetcher persisting 6 cross-asset Yahoo macro proxies into MacroLiquidityCreditMetric."""

    def __init__(
        self,
        session: AsyncSession,
        *,
        series_map: Optional[dict[str, tuple[str, str]]] = None,
        fetch_fn: Optional[Callable[..., Awaitable[Any]]] = None,
    ) -> None:
        self.session = session
        self.series_map = dict(series_map) if series_map is not None else dict(CROSS_ASSET_YAHOO_SERIES)
        self._fetch_fn = fetch_fn

    async def fetch_all(self, *, range_param: str = "4mo") -> dict[str, int]:
        """Fetch all configured cross-asset series and idempotently persist daily closes."""
        saved_by_metric: dict[str, int] = {}
        total_saved = 0

        for ticker, (metric_type, unit) in self.series_map.items():
            saved = await self._fetch_single(ticker, metric_type, unit, range_param=range_param)
            saved_by_metric[metric_type] = saved
            total_saved += saved

        if total_saved > 0:
            await safe_commit(self.session, label="CrossAssetMacro")
        return saved_by_metric

    async def _fetch_single(
        self,
        ticker: str,
        metric_type: str,
        unit: str,
        *,
        range_param: str = "4mo",
    ) -> int:
        result_item = await fetch_yahoo_chart_result(
            ticker,
            range_param=range_param,
            interval="1d",
            require_closes=True,
            fetch_fn=self._fetch_fn,
        )
        if result_item is None:
            logger.debug(f"[CrossAssetMacro] No chart result returned for {ticker}")
            return 0

        records = chart_result_to_close_records(result_item)
        if not records:
            return 0

        existing_stmt = select(MacroLiquidityCreditMetric.record_date).where(
            MacroLiquidityCreditMetric.metric_type == metric_type,
            MacroLiquidityCreditMetric.country == "US",
        )
        existing_rows = (await self.session.execute(existing_stmt)).scalars().all()
        existing_dates = {
            (dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)).date()
            for dt in existing_rows
            if isinstance(dt, datetime)
        }

        saved = 0
        prev_val: Optional[float] = None
        seen_day: set[object] = set()
        for ts_sec, close_val in records:
            if not math.isfinite(close_val) or close_val <= 0.0:
                continue
            dt_utc = datetime.fromtimestamp(int(ts_sec), tz=UTC)
            day_key = dt_utc.date()
            if day_key in seen_day:
                prev_val = close_val
                continue
            seen_day.add(day_key)
            if day_key in existing_dates:
                prev_val = close_val
                continue
            rec_dt = datetime(day_key.year, day_key.month, day_key.day, tzinfo=UTC)
            change_val = round(close_val - prev_val, 6) if prev_val is not None else None
            self.session.add(
                MacroLiquidityCreditMetric(
                    metric_type=metric_type,
                    country="US",
                    record_date=rec_dt,
                    value=round(float(close_val), 6),
                    previous_value=round(float(prev_val), 6) if prev_val is not None else None,
                    change_value=change_val,
                    unit=unit,
                    regime="NORMAL",
                    metadata_json=f'{{"ticker": "{ticker}", "source": "yahoo_chart_v8"}}',
                )
            )
            existing_dates.add(day_key)
            prev_val = close_val
            saved += 1

        if saved > 0:
            logger.info(f"[CrossAssetMacro] Saved {saved} daily observations for {metric_type} ({ticker})")
        return saved
