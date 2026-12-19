"""Shared rolling-correlation calculator dipakai baik oleh RiskGate
(per-trade heat check) maupun portfolio_correlation_gate (multi-trade
proposal filter), agar keduanya tidak pernah menilai korelasi dua simbol
secara berbeda. Fallback ke tabel statis hanya bila histori harga < 30
bar D1."""

import logging
import math

import pandas as pd

logger = logging.getLogger(__name__)

STATIC_CORRELATION_FALLBACK = {
    ("EURUSD", "GBPUSD"): 0.85,
    ("EURUSD", "AUDUSD"): 0.70,
    ("EURUSD", "USDJPY"): -0.80,
    ("GBPUSD", "AUDUSD"): 0.65,
    ("GBPUSD", "USDJPY"): -0.75,
    ("AUDUSD", "USDJPY"): -0.65,
    ("XAUUSD", "USDJPY"): -0.60,
    ("XAUUSD", "EURUSD"): 0.65,
    ("XAUUSD", "GBPUSD"): 0.55,
    ("XAUUSD", "AUDUSD"): 0.60,
    ("XAUUSD", "XTIUSD"): 0.45,
    ("XAUUSD", "BTCUSD"): 0.35,
    ("EURUSD", "XTIUSD"): 0.45,
    ("GBPUSD", "XTIUSD"): 0.40,
    ("AUDUSD", "XTIUSD"): 0.55,
    ("BTCUSD", "EURUSD"): 0.30,
    ("BTCUSD", "USDJPY"): -0.25,
    ("BTCUSD", "GBPUSD"): 0.25,
    ("BTCUSD", "AUDUSD"): 0.35,
    ("BTCUSD", "XTIUSD"): 0.20,
    ("USDJPY", "XTIUSD"): -0.40,
    ("XTIUSD", "XBRUSD"): 0.95,
    ("XBRUSD", "EURUSD"): 0.45,
    ("XBRUSD", "USDJPY"): -0.40,
    ("XAUUSD", "XBRUSD"): 0.45,
    ("XAUUSD", "US10Y"): -0.45,
    ("US10Y", "XAUUSD"): -0.45,
    ("USDJPY", "US10Y"): 0.65,
    ("US10Y", "USDJPY"): 0.65,
    ("EURUSD", "US10Y"): -0.50,
    ("US10Y", "EURUSD"): -0.50,
    ("XAUUSD", "US02Y"): -0.40,
    ("US02Y", "XAUUSD"): -0.40,
    ("USDJPY", "US02Y"): 0.60,
    ("US02Y", "USDJPY"): 0.60,
}

YIELD_TENOR_MAP = {
    "US10Y": "10Y",
    "10Y": "10Y",
    "US02Y": "2Y",
    "US2Y": "2Y",
    "2Y": "2Y",
    "US05Y": "5Y",
    "US5Y": "5Y",
    "5Y": "5Y",
    "US30Y": "30Y",
    "30Y": "30Y",
}


def is_crypto_or_commodity_symbol(sym: str) -> bool:
    s = (sym or "").upper()
    return any(k in s for k in ("BTC", "ETH", "SOL", "XRP", "BNB", "DOGE", "ADA", "XTI", "XBR", "XAU"))


def get_correlation_uncertainty_multiplier(sym1: str, sym2: str, source: str) -> float:
    """
    Mengembalikan sizing multiplier penalti jika fallback statis digunakan untuk aset non-stasioner.
    Default: 0.8x jika crypto/komoditas pada static fallback, 1.0x jika dynamic.
    """
    if "static_fallback" in source and (is_crypto_or_commodity_symbol(sym1) or is_crypto_or_commodity_symbol(sym2)):
        return 0.80
    return 1.00


def calculate_pearson_correlation(series_a: list[float], series_b: list[float]) -> float:
    """Calculate Pearson correlation coefficient between two equal-length return series."""
    if not series_a or not series_b or len(series_a) != len(series_b) or len(series_a) < 2:
        return 0.0

    from monika.core.native.rust_bridge import pearson_pair_f64

    rust_corr = pearson_pair_f64(series_a, series_b)
    if rust_corr is not None:
        return rust_corr

    n = len(series_a)
    mean_a = sum(series_a) / n
    mean_b = sum(series_b) / n

    diff_a = [x - mean_a for x in series_a]
    diff_b = [y - mean_b for y in series_b]

    cov = sum(da * db for da, db in zip(diff_a, diff_b))
    var_a = sum(da * da for da in diff_a)
    var_b = sum(db * db for db in diff_b)

    denom = math.sqrt(var_a * var_b)
    if denom == 0.0:
        return 0.0

    corr = cov / denom
    return max(-1.0, min(1.0, round(corr, 4)))


def _static_fallback(sym1: str, sym2: str) -> float:
    from monika.domain.market.instrument_identity import canonical_symbol

    s1 = canonical_symbol(sym1)
    s2 = canonical_symbol(sym2)
    val = STATIC_CORRELATION_FALLBACK.get((s1, s2)) or STATIC_CORRELATION_FALLBACK.get((s2, s1))
    if val is not None:
        res = val
    else:
        if (s1.endswith("USD") and s2.endswith("USD")) or (s1.startswith("USD") and s2.startswith("USD")):
            res = 0.65
        elif (s1.endswith("USD") and s2.startswith("USD")) or (s1.startswith("USD") and s2.endswith("USD")):
            res = -0.65
        else:
            # Conservative positive fallback between non-USD pairs to prevent under-estimating heat
            res = 0.50
    if is_crypto_or_commodity_symbol(s1) or is_crypto_or_commodity_symbol(s2):
        logger.warning(
            f"[DynamicCorrelation] Using static correlation fallback for {sym1}-{sym2}: {res:.2f} (D1 history < 20 bars). Exercise caution."
        )
    return res


from datetime import datetime
from typing import Any, Optional


async def get_rolling_correlation(
    session: Any,
    symbol1: str,
    symbol2: str,
    lookback_bars: int = 60,
    as_of: Optional[datetime] = None,
    method: str = "ewma",
    span: int = 30,
) -> tuple[float, str]:
    """
    Menghitung korelasi dinamis antara 2 instrumen dengan metode EWMA (default) atau rolling Pearson.
    EWMA (span=30, lambda ~0.94) memberikan bobot lebih tinggi pada data terkini untuk merespons regime shift.
    """
    if symbol1 == symbol2:
        return (1.0, "identity")
    try:
        from monika.domain.ports import get_default_risk_data_provider

        provider = get_default_risk_data_provider(session=session)
        if provider is None:
            return (_static_fallback(symbol1, symbol2), "static_fallback_provider_unavailable")

        async def _fetch_sym(sym: str):
            sym_clean = (sym or "").upper().replace("/", "")
            if sym_clean in ("DXY", "USDX"):
                return await provider.get_series_points(
                    symbol="DXY",
                    end_time=as_of,
                    limit=lookback_bars,
                    descending=True,
                    series_kind="dxy",
                    session=session,
                )
            if sym_clean in YIELD_TENOR_MAP:
                return await provider.get_series_points(
                    symbol=YIELD_TENOR_MAP[sym_clean],
                    end_time=as_of,
                    limit=lookback_bars,
                    descending=True,
                    series_kind="yield",
                    session=session,
                )
            return await provider.get_series_points(
                symbol=sym,
                timeframe="D1",
                end_time=as_of,
                limit=lookback_bars,
                descending=True,
                series_kind="ohlcv",
                session=session,
            )

        s1_rows = await _fetch_sym(symbol1)
        s2_rows = await _fetch_sym(symbol2)
        if len(s1_rows) < 20 or len(s2_rows) < 20:
            return (_static_fallback(symbol1, symbol2), "static_fallback_insufficient_history")
        df1 = pd.DataFrame(s1_rows, columns=["timestamp", "close1"])
        df2 = pd.DataFrame(s2_rows, columns=["timestamp", "close2"])
        df1["date"] = pd.to_datetime(df1["timestamp"]).dt.date
        df2["date"] = pd.to_datetime(df2["timestamp"]).dt.date
        df = df1.set_index("date")[["close1"]].join(df2.set_index("date")[["close2"]], how="inner").sort_index()
        if len(df) < 20:
            return (_static_fallback(symbol1, symbol2), "static_fallback_insufficient_overlap")
        df["ret1"] = df["close1"].pct_change()
        df["ret2"] = df["close2"].pct_change()

        valid_df = df.dropna(subset=["ret1", "ret2"])
        if len(valid_df) < 15:
            return (_static_fallback(symbol1, symbol2), "static_fallback_insufficient_returns")

        s_ret1 = pd.Series(valid_df["ret1"], dtype=float)
        s_ret2 = pd.Series(valid_df["ret2"], dtype=float)

        if method == "ewma":
            # Exponentially Weighted Moving Average Correlation (RiskMetrics lambda ~ 0.94)
            ewm_corr_series = s_ret1.ewm(span=span, min_periods=15).corr(s_ret2)
            corr_raw = ewm_corr_series.iloc[-1] if not ewm_corr_series.empty else float("nan")
            corr = float(corr_raw) if pd.notna(corr_raw) else float("nan")
            source = "dynamic_ewma"
            if math.isnan(corr):
                c_calc = s_ret1.corr(s_ret2)
                corr = float(c_calc) if pd.notna(c_calc) else float("nan")
                source = "dynamic_rolling"
        else:
            c_calc = s_ret1.corr(s_ret2)
            corr = float(c_calc) if pd.notna(c_calc) else float("nan")
            source = "dynamic_rolling"

        if math.isnan(corr):
            return (_static_fallback(symbol1, symbol2), "static_fallback_nan")
        return (float(corr), source)
    except Exception as e:
        logger.warning(f"Dynamic correlation failed ({symbol1}/{symbol2}): {e}. Using static fallback.")
        return (_static_fallback(symbol1, symbol2), "static_fallback_error")


async def compute_cross_asset_macro_correlation(
    session: Any,
    lookback_days: int = 60,
    as_of: Optional[datetime] = None,
) -> dict:
    """
    Computes cross-asset macro correlations joining DB Treasury Yields (US10Y, US02Y),
    Gold (XAUUSD), and Forex pairs (USDJPY, EURUSD).
    """
    from datetime import timedelta
    import monika.core.primitives.clock as clock

    ref_now = as_of or clock.now()
    cutoff = ref_now - timedelta(days=lookback_days + 30)

    try:
        from monika.domain.ports import get_default_risk_data_provider

        provider = get_default_risk_data_provider(session=session)
        if provider is None:
            return {}

        rows_10y = await provider.get_series_points(
            symbol="10Y",
            start_time=cutoff,
            end_time=ref_now,
            descending=False,
            series_kind="yield",
            session=session,
        )
        rows_2y = await provider.get_series_points(
            symbol="2Y",
            start_time=cutoff,
            end_time=ref_now,
            descending=False,
            series_kind="yield",
            session=session,
        )

        df_10y = pd.DataFrame(rows_10y, columns=["date", "us10y"]).dropna()
        df_2y = pd.DataFrame(rows_2y, columns=["date", "us2y"]).dropna()

        # 2. Fetch OHLCV D1 for Gold and FX
        rows_xau = await provider.get_series_points(
            symbol="XAUUSD",
            timeframe="D1",
            start_time=cutoff,
            end_time=ref_now,
            descending=False,
            series_kind="ohlcv",
            session=session,
        )
        rows_jpy = await provider.get_series_points(
            symbol="USDJPY",
            timeframe="D1",
            start_time=cutoff,
            end_time=ref_now,
            descending=False,
            series_kind="ohlcv",
            session=session,
        )

        df_xau = pd.DataFrame(rows_xau, columns=["date", "xauusd"]).dropna()
        df_jpy = pd.DataFrame(rows_jpy, columns=["date", "usdjpy"]).dropna()

        # Build unified date-indexed dataframe
        frames = []
        if not df_10y.empty:
            df_10y["date"] = pd.to_datetime(df_10y["date"]).dt.date
            frames.append(df_10y.set_index("date"))
        if not df_2y.empty:
            df_2y["date"] = pd.to_datetime(df_2y["date"]).dt.date
            frames.append(df_2y.set_index("date"))
        if not df_xau.empty:
            df_xau["date"] = pd.to_datetime(df_xau["date"]).dt.date
            frames.append(df_xau.set_index("date"))
        if not df_jpy.empty:
            df_jpy["date"] = pd.to_datetime(df_jpy["date"]).dt.date
            frames.append(df_jpy.set_index("date"))

        if not frames:
            return {
                "status": "fallback",
                "us10y_xau_corr": -0.45,
                "us10y_usdjpy_corr": 0.65,
                "yield_curve_10y_2y": 0.15,
                "is_inverted": False,
                "message": "Macro database history sparse; using benchmark baseline estimates.",
            }

        merged = pd.concat(frames, axis=1).sort_index().ffill().dropna()

        # Latest yield curve
        latest_10y = float(df_10y["us10y"].iloc[-1]) if not df_10y.empty else 4.25
        latest_2y = float(df_2y["us2y"].iloc[-1]) if not df_2y.empty else 4.10
        yield_spread = round(latest_10y - latest_2y, 3)

        corrs = {}
        if "us10y" in merged and "xauusd" in merged and len(merged) >= 10:
            s_10y = pd.Series(merged["us10y"], dtype=float).diff()
            s_xau = pd.Series(merged["xauusd"], dtype=float).pct_change()
            c_val = s_10y.corr(s_xau)
            corrs["us10y_xau_corr"] = round(float(c_val), 3) if pd.notna(c_val) else -0.45
        else:
            corrs["us10y_xau_corr"] = -0.45

        if "us10y" in merged and "usdjpy" in merged and len(merged) >= 10:
            s_10y = pd.Series(merged["us10y"], dtype=float).diff()
            s_jpy = pd.Series(merged["usdjpy"], dtype=float).pct_change()
            c_val = s_10y.corr(s_jpy)
            corrs["us10y_usdjpy_corr"] = round(float(c_val), 3) if pd.notna(c_val) else 0.65
        else:
            corrs["us10y_usdjpy_corr"] = 0.65

        return {
            "status": "success",
            "us10y_latest": latest_10y,
            "us2y_latest": latest_2y,
            "yield_curve_10y_2y": yield_spread,
            "is_inverted": yield_spread < 0,
            "us10y_xau_corr": corrs.get("us10y_xau_corr", -0.45),
            "us10y_usdjpy_corr": corrs.get("us10y_usdjpy_corr", 0.65),
            "data_points_analyzed": len(merged),
        }
    except Exception as exc:
        logger.warning(f"Failed calculating macro cross-asset correlation: {exc}")
        return {
            "status": "fallback",
            "us10y_xau_corr": -0.45,
            "us10y_usdjpy_corr": 0.65,
            "yield_curve_10y_2y": 0.15,
            "is_inverted": False,
            "error": str(exc),
        }
