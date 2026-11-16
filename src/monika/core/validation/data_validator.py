# ==============================================================================
# File: utils/data_validator.py
# ==============================================================================

"""Validator Data — Cek kebaruan (freshness) data di DB sebelum analisis."""

import logging
from datetime import date, datetime, timedelta, timezone, UTC
from typing import Optional
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from monika.infrastructure.database.models import FundamentalBrief, NewsItem, PriceOHLCV

logger = logging.getLogger("TradingAgent.DataValidator")
_NY_TZ = ZoneInfo("America/New_York")

DEFAULT_OHLCV_AGE = {"M15": 1.0, "H1": 3.0, "H4": 8.0, "D1": 48.0, "W1": 192.0}
DEFAULT_IND_AGE = {"H1": 3.0, "H4": 8.0, "D1": 48.0, "W1": 192.0}
DEFAULT_MACRO_AGE_DAYS = {
    "vix": 4.5,
    "treasury_yield": 4.5,
    "dxy": 4.5,
    "cot": 11.0,
    "fedwatch": 7.0,
}


def is_crypto_symbol(symbol: str) -> bool:
    """Cek apakah simbol merupakan aset crypto 24/7."""
    from monika.domain.market.instrument_identity import is_equity_cfd_symbol

    if is_equity_cfd_symbol(symbol):
        return False
    s = symbol.upper()
    prefixes = [
        "BTC",
        "ETH",
        "SOL",
        "XRP",
        "BNB",
        "DOGE",
        "ADA",
        "LTC",
        "AVAX",
        "LINK",
        "DOT",
        "UNI",
        "NEAR",
        "ATOM",
        "XLM",
        "MATIC",
    ]
    return any(s.startswith(p) for p in prefixes)


def _easter_sunday(year: int) -> date:
    """Anonymous Gregorian algorithm for Easter Sunday."""
    a = year % 19
    b = year // 100
    c = year % 100
    d = b // 4
    e = b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i = c // 4
    k = c % 4
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month = (h + l - 7 * m + 114) // 31
    day = ((h + l - 7 * m + 114) % 31) + 1
    return date(year, month, day)


def _observed_date(d: date) -> date:
    """Shift Sat->Fri and Sun->Mon for US federal/NYSE fixed-date holidays."""
    if d.weekday() == 5:
        return d - timedelta(days=1)
    if d.weekday() == 6:
        return d + timedelta(days=1)
    return d


def _nth_weekday(year: int, month: int, weekday: int, nth: int) -> date:
    """Return the nth (1-based) weekday (0=Mon..6=Sun) of given month/year."""
    first = date(year, month, 1)
    offset = (weekday - first.weekday()) % 7
    return first + timedelta(days=offset + (nth - 1) * 7)


def _last_weekday(year: int, month: int, weekday: int) -> date:
    """Return the last given weekday (0=Mon..6=Sun) of given month/year."""
    next_month = date(year + (month == 12), (month % 12) + 1, 1)
    last_day = next_month - timedelta(days=1)
    offset = (last_day.weekday() - weekday) % 7
    return last_day - timedelta(days=offset)


def _is_nyse_holiday(d: date) -> bool:
    """Check standard annual NYSE full-day market holidays."""
    y = d.year
    holidays = {
        _observed_date(date(y, 1, 1)),  # New Year's Day
        _observed_date(date(y + 1, 1, 1)),  # Dec 31 observed next-year New Year
        _nth_weekday(y, 1, 0, 3),  # MLK Jr. Day
        _nth_weekday(y, 2, 0, 3),  # Presidents' Day
        _easter_sunday(y) - timedelta(days=2),  # Good Friday
        _last_weekday(y, 5, 0),  # Memorial Day
        _observed_date(date(y, 6, 19)),  # Juneteenth
        _observed_date(date(y, 7, 4)),  # Independence Day
        _nth_weekday(y, 9, 0, 1),  # Labor Day
        _nth_weekday(y, 11, 3, 4),  # Thanksgiving
        _observed_date(date(y, 12, 25)),  # Christmas Day
    }
    return d in holidays


def is_equity_market_closed(dt: datetime) -> bool:
    """
    Cek apakah sesi reguler saham AS (NYSE/NASDAQ: 09:30 - 16:00 America/New_York) sedang tutup,
    termasuk akhir pekan, pra-pasar, pasca-pasar, dan hari libur NYSE.
    """
    utc_dt = dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)
    et_dt = utc_dt.astimezone(_NY_TZ)
    if et_dt.weekday() >= 5 or _is_nyse_holiday(et_dt.date()):
        return True
    mins = et_dt.hour * 60 + et_dt.minute
    return mins < (9 * 60 + 30) or mins >= (16 * 60)


def is_forex_market_closed(dt: datetime) -> bool:
    """
    Cek apakah pasar Forex/Komoditas sedang tutup (Weekend).
    Tutup: Jumat 22:00 UTC sampai Minggu 22:00 UTC.
    """
    weekday = dt.weekday()
    hour = dt.hour
    return (weekday == 5) or (weekday == 6 and hour < 22) or (weekday == 4 and hour >= 22)


def is_market_reopen_window(dt: datetime) -> bool:
    """
    Jendela pembukaan kembali pasar Forex (Minggu 22:00 UTC - Senin 04:00 UTC).
    Pada jendela ini, bar penutupan Jumat masih menjadi referensi utama sampai bar baru lengkap.
    """
    weekday = dt.weekday()
    hour = dt.hour
    return (weekday == 6 and hour >= 22) or (weekday == 0 and hour < 4)


async def validate_data_freshness(
    session: AsyncSession,
    symbols: list[str],
    timeframes: list[str],
    max_ohlcv_age_hours: dict | None = None,
    max_news_age_hours: float = 6.0,
    max_calendar_age_hours: float = 168.0,
    max_indicator_age_hours: dict | None = None,
    max_macro_age_days: dict | None = None,
    require_macro_data: bool = False,
    log_warning: bool = True,
) -> dict:
    """
    Cek apakah data cukup baru untuk analisis (Timeframe duration & Market hours aware).
    Returns: {"ready": bool, "warnings": list, "errors": list, "checked_at": str}
    """
    warnings = []
    errors = []
    from monika.core.primitives import clock

    now = clock.now()
    if now.tzinfo is None:
        now = now.replace(tzinfo=UTC)
    eod_cutoff = clock.get_eod_cutoff(now)

    ohlcv_thresholds = max_ohlcv_age_hours or DEFAULT_OHLCV_AGE
    ind_thresholds = max_indicator_age_hours or DEFAULT_IND_AGE
    macro_thresholds = max_macro_age_days or DEFAULT_MACRO_AGE_DAYS

    forex_closed = is_forex_market_closed(now)
    equity_closed = is_equity_market_closed(now)
    reopen_window = is_market_reopen_window(now)
    is_monday = now.weekday() == 0
    is_weekend_or_monday = forex_closed or is_monday

    from monika.domain.market.instrument_identity import is_equity_cfd_symbol

    # Check OHLCV freshness
    for symbol in symbols:
        is_crypto = is_crypto_symbol(symbol)
        is_eq = is_equity_cfd_symbol(symbol)
        sym_tfs = ["D1"] if (is_eq and "D1" in timeframes) else timeframes
        for tf in sym_tfs:
            tf_max_age = ohlcv_thresholds.get(tf, DEFAULT_OHLCV_AGE.get(tf, 8.0))
            ts_col = func.coalesce(PriceOHLCV.canonical_timestamp, PriceOHLCV.timestamp)
            latest = (
                await session.execute(
                    select(ts_col)
                    .where(PriceOHLCV.symbol == symbol)
                    .where(PriceOHLCV.timeframe == tf)
                    .where(PriceOHLCV.timestamp <= now)
                    .order_by(ts_col.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()

            if latest is None:
                errors.append(f"No OHLCV data for {symbol}/{tf}")
            else:
                if latest.tzinfo is None:
                    latest = latest.replace(tzinfo=UTC)
                age_hours = (now - latest).total_seconds() / 3600

                # Jika pasar non-crypto sedang tutup akhir pekan, data penutupan Jumat adalah normal
                if not is_crypto and forex_closed:
                    continue
                if is_eq and equity_closed and tf == "D1" and age_hours <= 120.0:
                    continue

                # Toleransi saat pembukaan pasar Senin / jeda akhir pekan
                is_friday_close = (
                    latest.weekday() in (4, 5) and (tf == "D1" or latest.hour >= 16)
                ) or latest.weekday() == 5
                weekend_d1_allowance = (
                    72.0
                    if ((not is_crypto and (reopen_window or is_monday) and tf == "D1") or (is_eq and tf == "D1"))
                    else 0.0
                )
                weekend_htf_allowance = (
                    48.0 if (not is_crypto and (reopen_window or is_monday) and is_friday_close) else 0.0
                )
                effective_max_age = tf_max_age + max(weekend_d1_allowance, weekend_htf_allowance)

                if age_hours > effective_max_age:
                    errors.append(f"{symbol}/{tf} OHLCV is {age_hours:.1f}h old (stale)")

    # Check Indicator freshness
    from monika.infrastructure.database.models import TechnicalIndicator

    for symbol in symbols:
        is_crypto = is_crypto_symbol(symbol)
        is_eq = is_equity_cfd_symbol(symbol)
        sym_tfs = ["D1"] if (is_eq and "D1" in timeframes) else timeframes
        for tf in sym_tfs:
            if tf == "M15":
                continue  # M15 only used for OHLCV paper trade tracking, no indicators
            tf_ind_max_age = ind_thresholds.get(tf, DEFAULT_IND_AGE.get(tf, 8.0))
            latest_ind = (
                await session.execute(
                    select(TechnicalIndicator.timestamp)
                    .where(TechnicalIndicator.symbol == symbol)
                    .where(TechnicalIndicator.timeframe == tf)
                    .where(TechnicalIndicator.timestamp <= now)
                    .order_by(TechnicalIndicator.timestamp.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()

            if latest_ind is None:
                errors.append(f"No TechnicalIndicator data for {symbol}/{tf}")
            else:
                if latest_ind.tzinfo is None:
                    latest_ind = latest_ind.replace(tzinfo=UTC)
                ind_age_hours = (now - latest_ind).total_seconds() / 3600

                if not is_crypto and forex_closed:
                    continue
                if is_eq and equity_closed and tf == "D1" and ind_age_hours <= 120.0:
                    continue

                is_friday_close_ind = (
                    latest_ind.weekday() in (4, 5) and (tf == "D1" or latest_ind.hour >= 16)
                ) or latest_ind.weekday() == 5
                weekend_d1_ind_allowance = (
                    72.0
                    if ((not is_crypto and (reopen_window or is_monday) and tf == "D1") or (is_eq and tf == "D1"))
                    else 0.0
                )
                weekend_htf_ind_allowance = (
                    48.0 if (not is_crypto and (reopen_window or is_monday) and is_friday_close_ind) else 0.0
                )
                effective_ind_max_age = tf_ind_max_age + max(weekend_d1_ind_allowance, weekend_htf_ind_allowance)
                if ind_age_hours > effective_ind_max_age:
                    errors.append(f"{symbol}/{tf} Indicator is {ind_age_hours:.1f}h old (stale)")

    # Check news freshness
    latest_news = (
        await session.execute(select(func.max(NewsItem.fetched_at)).where(NewsItem.fetched_at <= now))
    ).scalar_one_or_none()

    if latest_news is None:
        errors.append("No news items in database")
    else:
        if latest_news.tzinfo is None:
            latest_news = latest_news.replace(tzinfo=UTC)
        news_age = (now - latest_news).total_seconds() / 3600
        eff_max_news_age = max_news_age_hours + (48.0 if forex_closed else 0.0)
        if news_age > eff_max_news_age:
            warnings.append(f"Latest news is {news_age:.1f}h old")

    # Check macro data freshness
    from datetime import date

    from monika.infrastructure.database.models import (
        COTReport,
        DXYData,
        EconomicCalendar,
        FedWatchProbability,
        TreasuryYield,
        VIXData,
    )

    cal_max_days = 2.0 if require_macro_data else (max_calendar_age_hours / 24.0)
    latest_cal = (
        await session.execute(select(func.max(EconomicCalendar.event_time)).where(EconomicCalendar.event_time <= now))
    ).scalar_one_or_none()
    if latest_cal is not None:
        if latest_cal.tzinfo is None:
            latest_cal = latest_cal.replace(tzinfo=UTC)
        cal_age_days = (now - latest_cal).total_seconds() / 86400
        if cal_age_days > cal_max_days:
            msg = f"Economic calendar data is {cal_age_days:.1f} days old (stale, max {cal_max_days:.1f}d)"
            if require_macro_data and not forex_closed and cal_age_days > 2.0:
                errors.append(msg)
            else:
                warnings.append(msg)
    else:
        msg = "Economic calendar data is empty (0 rows in DB)"
        if require_macro_data:
            errors.append(msg)
        else:
            warnings.append(msg)

    # 1. VIX Data
    vix_cfg_limit = float(macro_thresholds.get("vix", 4.5))
    eff_vix_max_days = vix_cfg_limit if is_weekend_or_monday else min(vix_cfg_limit, 3.0)
    latest_vix = (
        await session.execute(select(func.max(VIXData.date)).where(VIXData.date <= eod_cutoff))
    ).scalar_one_or_none()
    if latest_vix is not None:
        vix_dt = (
            datetime.combine(latest_vix, datetime.min.time(), tzinfo=UTC)
            if isinstance(latest_vix, date) and not isinstance(latest_vix, datetime)
            else latest_vix
        )
        if vix_dt.tzinfo is None:
            vix_dt = vix_dt.replace(tzinfo=UTC)
        vix_age_days = (now - vix_dt).total_seconds() / 86400
        if vix_age_days > eff_vix_max_days:
            warnings.append(f"VIX data is {vix_age_days:.1f} days old (stale)")
    else:
        msg = "VIX data is empty (0 rows in DB)"
        if require_macro_data:
            errors.append(msg)
        else:
            warnings.append(msg)

    # 2. Treasury Yields
    yield_cfg_limit = float(macro_thresholds.get("treasury_yield", 4.5))
    eff_yield_max = yield_cfg_limit if is_weekend_or_monday else min(yield_cfg_limit, 3.0)
    latest_yield = (
        await session.execute(select(func.max(TreasuryYield.date)).where(TreasuryYield.date <= eod_cutoff))
    ).scalar_one_or_none()
    if latest_yield is not None:
        y_dt = (
            datetime.combine(latest_yield, datetime.min.time(), tzinfo=UTC)
            if isinstance(latest_yield, date) and not isinstance(latest_yield, datetime)
            else latest_yield
        )
        if y_dt.tzinfo is None:
            y_dt = y_dt.replace(tzinfo=UTC)
        yield_age_days = (now - y_dt).total_seconds() / 86400
        if yield_age_days > eff_yield_max:
            warnings.append(f"Treasury yield data is {yield_age_days:.1f} days old (stale)")
    else:
        msg = "Treasury yield data is empty (0 rows in DB)"
        if require_macro_data:
            errors.append(msg)
        else:
            warnings.append(msg)

    # 3. DXY
    dxy_cfg_limit = float(macro_thresholds.get("dxy", 4.5))
    eff_dxy_max = dxy_cfg_limit if is_weekend_or_monday else min(dxy_cfg_limit, 3.0)
    latest_dxy = (
        await session.execute(select(func.max(DXYData.date)).where(DXYData.date <= eod_cutoff))
    ).scalar_one_or_none()
    if latest_dxy is not None:
        d_dt = (
            datetime.combine(latest_dxy, datetime.min.time(), tzinfo=UTC)
            if isinstance(latest_dxy, date) and not isinstance(latest_dxy, datetime)
            else latest_dxy
        )
        if d_dt.tzinfo is None:
            d_dt = d_dt.replace(tzinfo=UTC)
        dxy_age_days = (now - d_dt).total_seconds() / 86400
        if dxy_age_days > eff_dxy_max:
            warnings.append(f"DXY data is {dxy_age_days:.1f} days old (stale)")
    else:
        msg = "DXY data is empty (0 rows in DB)"
        if require_macro_data:
            errors.append(msg)
        else:
            warnings.append(msg)

    # 4. COT Report (Weekly CFTC)
    cot_max_days = float(macro_thresholds.get("cot", 11.0))
    latest_cot = (
        await session.execute(select(func.max(COTReport.report_date)).where(COTReport.report_date <= now.date()))
    ).scalar_one_or_none()
    if latest_cot is not None:
        cot_dt = (
            datetime.combine(latest_cot, datetime.min.time(), tzinfo=UTC)
            if isinstance(latest_cot, date) and not isinstance(latest_cot, datetime)
            else latest_cot
        )
        if cot_dt.tzinfo is None:
            cot_dt = cot_dt.replace(tzinfo=UTC)
        cot_age_days = (now - cot_dt).total_seconds() / 86400
        if cot_age_days > cot_max_days:
            warnings.append(f"COT report data is {cot_age_days:.1f} days old (stale)")
    else:
        warnings.append("COT report data is empty (0 rows in DB)")

    # 5. FedWatch Probabilities
    fedwatch_max_days = float(macro_thresholds.get("fedwatch", 7.0))
    latest_fedwatch = (
        await session.execute(
            select(func.max(FedWatchProbability.fetched_at)).where(FedWatchProbability.fetched_at <= now)
        )
    ).scalar_one_or_none()
    if latest_fedwatch is not None:
        if latest_fedwatch.tzinfo is None:
            latest_fedwatch = latest_fedwatch.replace(tzinfo=UTC)
        fedwatch_age_days = (now - latest_fedwatch).total_seconds() / 86400
        if fedwatch_age_days > fedwatch_max_days:
            warnings.append(f"FedWatch probability data is {fedwatch_age_days:.1f} days old (stale)")
    else:
        warnings.append("FedWatch probability data is empty (0 rows in DB)")

    ready = len(errors) == 0

    result = {
        "ready": ready,
        "warnings": warnings,
        "errors": errors,
        "checked_at": now.isoformat(),
        "market_closed": forex_closed,
    }

    if errors:
        log_msg = (
            f"Data freshness validation: {len(errors)} items stale (Market closed/weekend: stale data expected). {' | '.join(errors[:2])}..."
            if forex_closed and len(errors) > 2
            else f"Data freshness validation failed. Errors ({len(errors)}): {' | '.join(errors[:3])}..."
            if len(errors) > 3
            else f"Data freshness validation failed: {' | '.join(errors)}"
        )
        if forex_closed or not log_warning:
            logger.debug(log_msg)
        else:
            logger.warning(log_msg)

    return result


def is_spread_acceptable(symbol: str, bid: float, ask: float) -> bool:
    """Memeriksa apakah spread dalam batas aman (maks 5x spread normal)."""
    if bid is None or ask is None:
        logger.warning(f"SPREAD CIRCUIT BREAKER: Missing prices for {symbol} (bid={bid}, ask={ask}). Trading blocked.")
        return False
    try:
        b, a = float(bid), float(ask)
    except TypeError, ValueError:
        logger.warning(
            f"SPREAD CIRCUIT BREAKER: Non-numeric prices for {symbol} (bid={bid}, ask={ask}). Trading blocked."
        )
        return False

    import math

    if not (math.isfinite(b) and math.isfinite(a)) or b <= 0.0 or a <= 0.0 or a < b:
        logger.warning(
            f"SPREAD CIRCUIT BREAKER: Non-finite, non-positive, or inverted prices for {symbol} (bid={bid}, ask={ask}). Trading blocked."
        )
        return False
    spread = a - b
    sym = (symbol or "").strip().upper()

    typical_spreads = {
        "XAUUSD": 0.50,  # 50 cents
        "XAGUSD": 0.05,  # 5 cents
        "US500": 0.60,  # 0.6 index points
        "EURUSD": 0.00015,  # 1.5 pips
        "GBPUSD": 0.00020,  # 2.0 pips
        "USDJPY": 0.015,  # 1.5 pips (0.01 per pip)
        "AUDUSD": 0.00018,  # 1.8 pips
        "BTCUSD": 30.0,  # $30 typical spread on MT5 crypto CFD
        "XTIUSD": 0.030,  # 3 cents ($3 per lot)
        "XBRUSD": 0.040,  # 4 cents ($40 per lot)
    }

    if sym in typical_spreads:
        typical = typical_spreads[sym]
    else:
        from monika.domain.market.instrument_identity import is_equity_cfd_symbol, resolve_instrument_identity

        if is_equity_cfd_symbol(sym):
            # Equity CFD spreads are bounded at max(0.05, bid * 0.0025), i.e. 5x typical
            typical = max(0.01, b * 0.0005)
        else:
            ident = resolve_instrument_identity(sym)
            typical = (ident.pip_size * 2.0) if ident and ident.pip_size else 0.0005

    if spread > (typical * 5):
        logger.warning(
            f"SPREAD CIRCUIT BREAKER: {symbol} spread is {spread:.5f} (typical: {typical}). Trading blocked."
        )
        return False

    return True


async def check_data_coherence(
    session: AsyncSession,
    symbol: str,
    max_age_hours: float | None = None,
    max_ohlcv_age_hours: dict | None = None,
    max_indicator_age_hours: dict | None = None,
) -> dict:
    """
    Pastikan semua data teknikal untuk satu simbol
    memiliki timestamp yang coherent (tidak ada yang terlalu stale)
    dengan batas usia berbasis timeframe (D1: 32h, H4: 8h).
    """
    from sqlalchemy import select

    from monika.core.primitives.clock import now as get_clock_now
    from monika.infrastructure.database.models import PriceOHLCV, TechnicalIndicator

    now = get_clock_now()
    if now.tzinfo is None:
        now = now.replace(tzinfo=UTC)

    issues = []
    is_crypto = is_crypto_symbol(symbol)
    from monika.domain.market.instrument_identity import is_equity_cfd_symbol

    is_eq = is_equity_cfd_symbol(symbol)
    forex_closed = is_forex_market_closed(now)
    equity_closed = is_equity_market_closed(now)
    reopen_window = is_market_reopen_window(now)
    is_monday = now.weekday() == 0

    ohlcv_thresholds = max_ohlcv_age_hours or DEFAULT_OHLCV_AGE
    ind_thresholds = max_indicator_age_hours or DEFAULT_IND_AGE

    target_tfs = ["D1"] if is_eq else ["H4", "D1"]
    for tf in target_tfs:
        if max_age_hours is not None and max_ohlcv_age_hours is None:
            tf_ohlcv_max = max_age_hours if tf == "H4" else DEFAULT_OHLCV_AGE.get(tf, 48.0)
            tf_ind_max = max_age_hours if tf == "H4" else DEFAULT_IND_AGE.get(tf, 48.0)
        else:
            tf_ohlcv_max = ohlcv_thresholds.get(tf, DEFAULT_OHLCV_AGE.get(tf, 8.0))
            tf_ind_max = ind_thresholds.get(tf, DEFAULT_IND_AGE.get(tf, 8.0))

        weekend_d1_allowance = (
            72.0 if ((not is_crypto and (reopen_window or is_monday) and tf == "D1") or (is_eq and tf == "D1")) else 0.0
        )
        weekend_htf_allowance = 48.0 if (not is_crypto and (forex_closed or reopen_window or is_monday)) else 0.0
        effective_ohlcv_max = tf_ohlcv_max + max(weekend_d1_allowance, weekend_htf_allowance)
        effective_ind_max = tf_ind_max + max(weekend_d1_allowance, weekend_htf_allowance)

        # Check OHLCV
        latest_price = (
            await session.execute(
                select(PriceOHLCV.timestamp)
                .where(PriceOHLCV.symbol == symbol)
                .where(PriceOHLCV.timeframe == tf)
                .where(PriceOHLCV.timestamp <= now)
                .order_by(PriceOHLCV.timestamp.desc())
                .limit(1)
            )
        ).scalar_one_or_none()

        # Check Indicators
        latest_ind = (
            await session.execute(
                select(TechnicalIndicator.timestamp)
                .where(TechnicalIndicator.symbol == symbol)
                .where(TechnicalIndicator.timeframe == tf)
                .where(TechnicalIndicator.timestamp <= now)
                .order_by(TechnicalIndicator.timestamp.desc())
                .limit(1)
            )
        ).scalar_one_or_none()

        if latest_price and latest_ind:
            if latest_price.tzinfo is None:
                latest_price = latest_price.replace(tzinfo=UTC)
            if latest_ind.tzinfo is None:
                latest_ind = latest_ind.replace(tzinfo=UTC)

            price_age = (now - latest_price).total_seconds() / 3600
            ind_age = (now - latest_ind).total_seconds() / 3600

            # Check desync between indicator and price based on timeframe duration
            max_allowed_desync = {"M15": 0.5, "H1": 1.5, "H4": 4.5, "D1": 25.0}.get(tf, 2.0)
            time_diff = abs((latest_ind - latest_price).total_seconds()) / 3600
            if time_diff > max_allowed_desync:
                issues.append(
                    f"{symbol}/{tf}: Indicator timestamp ({latest_ind}) "
                    f"differs from OHLCV ({latest_price}) by {time_diff:.1f}h (allowed: {max_allowed_desync}h) "
                    f"— indicators may not reflect latest prices"
                )

            skip_closed_age = (not is_crypto and forex_closed) or (
                is_eq and equity_closed and tf == "D1" and price_age <= 120.0
            )
            if not skip_closed_age and price_age > effective_ohlcv_max:
                issues.append(f"{symbol}/{tf}: OHLCV is {price_age:.1f}h old")

            skip_closed_ind = (not is_crypto and forex_closed) or (
                is_eq and equity_closed and tf == "D1" and ind_age <= 120.0
            )
            if not skip_closed_ind and ind_age > effective_ind_max:
                issues.append(f"{symbol}/{tf}: Indicator is {ind_age:.1f}h old")
        elif not latest_price:
            issues.append(f"{symbol}/{tf}: No OHLCV data")
        elif not latest_ind:
            issues.append(f"{symbol}/{tf}: No Indicator data")

    return {"symbol": symbol, "coherent": len(issues) == 0, "issues": issues}
