"""Dual-series fail-closed VIX / VIX3M term-structure query helper for SqlAlchemyRiskRepository."""

from __future__ import annotations

from datetime import date, datetime, timedelta
import math
from zoneinfo import ZoneInfo

from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

import monika.core.primitives.clock as clock
from monika.core.validation.market_calendar import is_nyse_holiday
from monika.infrastructure.database.models import MacroLiquidityCreditMetric, VIXData

_NY_TZ = ZoneInfo("America/New_York")


def _count_nyse_trading_days_between(start_date: date, end_date: date) -> int:
    """Count NYSE trading days strictly inside ``(start_date, end_date]``."""
    if end_date <= start_date:
        return 0
    count = 0
    cur = start_date + timedelta(days=1)
    while cur <= end_date:
        if cur.weekday() < 5 and not is_nyse_holiday(cur):
            count += 1
        cur += timedelta(days=1)
    return count


async def query_vix_term_structure(
    session: AsyncSession,
    *,
    as_of: datetime | None = None,
) -> tuple[float | None, float | None, int | None]:
    """Return ``(vix, vix3m, nyse_trading_days_age)`` failing closed on missing/skewed/non-finite series."""
    ref_utc = clock.ensure_utc(as_of) or clock.now()
    eod_cutoff = clock.get_eod_cutoff(ref_utc)

    vix_stmt = select(VIXData).where(VIXData.date <= eod_cutoff).order_by(desc(VIXData.date)).limit(1)
    vix3m_stmt = (
        select(MacroLiquidityCreditMetric)
        .where(
            MacroLiquidityCreditMetric.metric_type == "YAHOO_VIX3M",
            MacroLiquidityCreditMetric.country == "US",
            MacroLiquidityCreditMetric.record_date <= eod_cutoff,
        )
        .order_by(desc(MacroLiquidityCreditMetric.record_date))
        .limit(1)
    )
    vix_row = (await session.execute(vix_stmt)).scalar_one_or_none()
    vix3m_row = (await session.execute(vix3m_stmt)).scalar_one_or_none()
    if vix_row is None or vix3m_row is None:
        return None, None, None
    if vix_row.close is None or vix3m_row.value is None:
        return None, None, None
    vix_val = float(vix_row.close)
    vix3m_val = float(vix3m_row.value)
    if not math.isfinite(vix_val) or not math.isfinite(vix3m_val) or vix_val <= 0.0 or vix3m_val <= 0.0:
        return None, None, None

    vix_utc = clock.ensure_utc(vix_row.date)
    vix3m_utc = clock.ensure_utc(vix3m_row.record_date)
    if vix_utc is None or vix3m_utc is None:
        return None, None, None

    vix_date = vix_utc.date()
    vix3m_date = vix3m_utc.date()
    min_d, max_d = (vix_date, vix3m_date) if vix_date <= vix3m_date else (vix3m_date, vix_date)
    if _count_nyse_trading_days_between(min_d, max_d) > 2:
        return None, None, None

    ref_ny_date = ref_utc.astimezone(_NY_TZ).date()
    age = _count_nyse_trading_days_between(min_d, ref_ny_date)
    return vix_val, vix3m_val, age


__all__ = ["query_vix_term_structure"]
