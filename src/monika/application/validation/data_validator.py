# ==============================================================================
# File: utils/data_validator.py
# ==============================================================================

"""Validator Data — Cek kebaruan (freshness) data di DB sebelum analisis."""

import logging
from datetime import UTC, date, datetime, timedelta
from typing import Any, Optional

from monika.core.validation.market_calendar import (
    _NY_TZ,
    _easter_sunday,
    _is_nyse_holiday,
    _last_weekday,
    _nth_weekday,
    _observed_date,
    is_equity_market_closed,
    is_forex_market_closed,
    is_market_reopen_window,
    is_regional_index_market_closed,
)
from monika.domain.ports.calibration_validation_store_port import CalibrationValidationStorePort

logger = logging.getLogger("TradingAgent.DataValidator")


def _resolve_store(store: Optional[CalibrationValidationStorePort] = None) -> CalibrationValidationStorePort:
    from monika.application.bootstrap import resolve_port

    return resolve_port("calibration_validation_store", CalibrationValidationStorePort, store)


DEFAULT_OHLCV_AGE = {"M15": 1.0, "H1": 3.0, "H4": 8.0, "D1": 48.0, "W1": 192.0}
DEFAULT_IND_AGE = {"M15": 1.0, "H1": 3.0, "H4": 8.0, "D1": 48.0, "W1": 192.0}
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


async def validate_data_freshness(
    session: Any,
    symbols: list[str],
    timeframes: list[str],
    max_ohlcv_age_hours: dict | None = None,
    max_news_age_hours: float = 6.0,
    max_calendar_age_hours: float = 168.0,
    max_indicator_age_hours: dict | None = None,
    max_macro_age_days: dict | None = None,
    require_macro_data: bool = False,
    log_warning: bool = True,
    *,
    store: Optional[CalibrationValidationStorePort] = None,
    settings: dict[str, Any] | None = None,
    as_of: datetime | None = None,
) -> dict:
    """
    Cek apakah data cukup baru untuk analisis (Timeframe duration & Market hours aware).
    Returns: {"ready": bool, "warnings": list, "errors": list, "checked_at": str}
    """
    repo = _resolve_store(store)
    warnings = []
    errors = []
    from monika.core.primitives import clock

    now = as_of if as_of is not None else clock.now()
    if now.tzinfo is None:
        now = now.replace(tzinfo=UTC)
    eod_cutoff = clock.get_eod_cutoff(now)

    dq_cfg = settings.get("data_quality", {}) if isinstance(settings, dict) else {}
    dq_cfg = dq_cfg if isinstance(dq_cfg, dict) else {}
    raw_ohlcv = dq_cfg.get("max_ohlcv_age_hours")
    raw_ind = dq_cfg.get("max_indicator_age_hours")
    raw_macro = dq_cfg.get("max_macro_age_days")
    ohlcv_thresholds: dict[str, Any] = max_ohlcv_age_hours or (
        raw_ohlcv if isinstance(raw_ohlcv, dict) else DEFAULT_OHLCV_AGE
    )
    ind_thresholds: dict[str, Any] = max_indicator_age_hours or (
        raw_ind if isinstance(raw_ind, dict) else DEFAULT_IND_AGE
    )
    macro_thresholds: dict[str, Any] = max_macro_age_days or (
        raw_macro if isinstance(raw_macro, dict) else DEFAULT_MACRO_AGE_DAYS
    )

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
            latest = await repo.get_latest_ohlcv_timestamp(symbol, tf, as_of=now, use_canonical=True, tx=session)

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
                if is_regional_index_market_closed(symbol, now):
                    regional_cap = 64.0 if (is_monday or reopen_window) else 16.0
                    if tf in ("D1", "W1"):
                        regional_cap = max(regional_cap, float(tf_max_age))
                    if age_hours <= regional_cap:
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
    for symbol in symbols:
        is_crypto = is_crypto_symbol(symbol)
        is_eq = is_equity_cfd_symbol(symbol)
        sym_tfs = ["D1"] if (is_eq and "D1" in timeframes) else timeframes
        for tf in sym_tfs:
            if tf == "M15":
                continue  # M15 only used for OHLCV paper trade tracking, no indicators
            tf_ind_max_age = ind_thresholds.get(tf, DEFAULT_IND_AGE.get(tf, 8.0))
            latest_ind = await repo.get_latest_indicator_timestamp(symbol, tf, as_of=now, tx=session)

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
                if is_regional_index_market_closed(symbol, now):
                    regional_ind_cap = 64.0 if (is_monday or reopen_window) else 16.0
                    if tf in ("D1", "W1"):
                        regional_ind_cap = max(regional_ind_cap, float(tf_ind_max_age))
                    if ind_age_hours <= regional_ind_cap:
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

    # Check news & macro data freshness
    macro_ts = await repo.get_macro_freshness_timestamps(as_of=now, eod_cutoff=eod_cutoff, tx=session)
    latest_news = macro_ts.latest_news

    if latest_news is None:
        errors.append("No news items in database")
    else:
        if latest_news.tzinfo is None:
            latest_news = latest_news.replace(tzinfo=UTC)
        news_age = (now - latest_news).total_seconds() / 3600
        eff_max_news_age = max_news_age_hours + (48.0 if forex_closed else 0.0)
        if news_age > eff_max_news_age:
            warnings.append(f"Latest news is {news_age:.1f}h old")

    cal_max_days = 2.0 if require_macro_data else (max_calendar_age_hours / 24.0)
    latest_cal = macro_ts.latest_calendar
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
    latest_vix = macro_ts.latest_vix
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
    latest_yield = macro_ts.latest_yield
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
    latest_dxy = macro_ts.latest_dxy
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
    latest_cot = macro_ts.latest_cot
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
    latest_fedwatch = macro_ts.latest_fedwatch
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
            from monika.domain.execution.market_friction import ASSET_FRICTION_PROFILE

            ident = resolve_instrument_identity(sym)
            pip_sz = float(ident.pip_size) if ident and ident.pip_size else 0.0
            fric_row = ASSET_FRICTION_PROFILE.get(sym)
            if fric_row is not None and pip_sz > 0:
                typical = float(fric_row.get("spread_pips", 2.0)) * pip_sz
            else:
                typical = (pip_sz * 2.0) if pip_sz > 0 else 0.0005

    if spread > (typical * 5):
        logger.warning(
            f"SPREAD CIRCUIT BREAKER: {symbol} spread is {spread:.5f} (typical: {typical}). Trading blocked."
        )
        return False

    return True


async def check_data_coherence(
    session: Any,
    symbol: str,
    max_age_hours: float | None = None,
    max_ohlcv_age_hours: dict | None = None,
    max_indicator_age_hours: dict | None = None,
    *,
    store: Optional[CalibrationValidationStorePort] = None,
) -> dict:
    """
    Pastikan semua data teknikal untuk satu simbol
    memiliki timestamp yang coherent (tidak ada yang terlalu stale)
    dengan batas usia berbasis timeframe (D1: 32h, H4: 8h).
    """
    from monika.core.primitives.clock import now as get_clock_now

    repo = _resolve_store(store)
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
        latest_price = await repo.get_latest_ohlcv_timestamp(symbol, tf, as_of=now, use_canonical=False, tx=session)

        # Check Indicators
        latest_ind = await repo.get_latest_indicator_timestamp(symbol, tf, as_of=now, tx=session)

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

            regional_closed = is_regional_index_market_closed(symbol, now)
            regional_coh_cap = 64.0 if (is_monday or reopen_window) else 16.0
            skip_closed_age = (
                (not is_crypto and forex_closed)
                or (is_eq and equity_closed and tf == "D1" and price_age <= 120.0)
                or (regional_closed and price_age <= max(regional_coh_cap, float(tf_ohlcv_max)))
            )
            if not skip_closed_age and price_age > effective_ohlcv_max:
                issues.append(f"{symbol}/{tf}: OHLCV is {price_age:.1f}h old")

            skip_closed_ind = (
                (not is_crypto and forex_closed)
                or (is_eq and equity_closed and tf == "D1" and ind_age <= 120.0)
                or (regional_closed and ind_age <= max(regional_coh_cap, float(tf_ind_max)))
            )
            if not skip_closed_ind and ind_age > effective_ind_max:
                issues.append(f"{symbol}/{tf}: Indicator is {ind_age:.1f}h old")
        elif not latest_price:
            issues.append(f"{symbol}/{tf}: No OHLCV data")
        else:
            issues.append(f"{symbol}/{tf}: No Indicator data")

    return {"symbol": symbol, "coherent": len(issues) == 0, "issues": issues}
