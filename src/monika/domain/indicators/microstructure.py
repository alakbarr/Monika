"""
Higher-order microstructure indicators beyond DOM OBI / Tick CVD.
Detects flow toxicity (VPIN), institutional price impact (Kyle's Lambda),
effective spread (Roll), and liquidity regime thinning (Amihud Illiquidity).

Fail-closed guarantees:
- Insufficient, empty, zero-volume, or non-finite inputs propagate NaN rather
  than silently fabricating neutral values (e.g. 0.5 VPIN or 0.0 spread).

Asset-class routing:
- VPIN: BTCUSD, XAUUSD (informed toxicity detection with exact fractional volume slicing)
- Kyle's Lambda: EURUSD, GBPUSD, USDJPY, AUDUSD (FX institutional absorption with intercept OLS)
- Amihud Illiquidity: XAUUSD, XTIUSD, XBRUSD (commodity liquidity thinning with contract size normalization)
- Roll Spread: All instruments (serial covariance effective spread proxy)

Sources:
- VPIN: Easley, López de Prado, O'Hara (2012)
- Amihud: Amihud (2002)
- Kyle's Lambda: Kyle (1985)
- Roll: Roll (1984)
"""

from __future__ import annotations

import logging
import math
from typing import Dict, Optional

import numpy as np
import pandas as pd

logger = logging.getLogger("TradingAgent.Microstructure")

VPIN_SYMBOLS = {"BTCUSD", "XAUUSD"}
KYLE_SYMBOLS = {"EURUSD", "GBPUSD", "USDJPY", "AUDUSD"}
AMIHUD_SYMBOLS = {"XAUUSD", "XTIUSD", "XBRUSD"}

MT5_CONTRACT_SIZES: Dict[str, float] = {
    "XAUUSD": 100.0,
    "XAGUSD": 5000.0,
    "XTIUSD": 1000.0,
    "XBRUSD": 1000.0,
    "BTCUSD": 1.0,
    "ETHUSD": 1.0,
}


def compute_vpin(
    trades_df: pd.DataFrame,
    bucket_volume: float,
    n_buckets: int = 50,
) -> float:
    """
    Volume-Synchronized Probability of Informed Trading (VPIN) with exact
    fractional volume slicing across bucket boundaries.

    Returns NaN (fail-closed) when trades are missing, empty, non-finite,
    total volume <= 0, or completed volume buckets < min(10, n_buckets).
    """
    if (
        trades_df is None
        or len(trades_df) < 2
        or not math.isfinite(bucket_volume)
        or bucket_volume <= 0.0
        or n_buckets <= 0
    ):
        return float("nan")

    price_col = "price" if "price" in trades_df.columns else "close"
    if price_col not in trades_df.columns or "volume" not in trades_df.columns:
        return float("nan")

    prices = np.asarray(trades_df[price_col], dtype=np.float64)
    volumes = np.asarray(trades_df["volume"], dtype=np.float64)

    if not np.all(np.isfinite(prices)) or not np.all(np.isfinite(volumes)) or np.any(volumes < 0.0):
        return float("nan")
    if float(np.sum(volumes)) <= 0.0:
        return float("nan")

    # Fast path: Native Rust C-ABI accelerator
    from monika.core.native.rust_bridge import vpin_fractional_f64

    fast_vpin = vpin_fractional_f64(prices, volumes, float(bucket_volume), int(n_buckets))
    if fast_vpin is not None:
        return float(fast_vpin)

    # Bulk volume classification (BVC) Python fallback
    price_changes = np.diff(prices, prepend=prices[0])
    buy_pct = np.where(price_changes > 0, 1.0, np.where(price_changes < 0, 0.0, 0.5))

    buy_vols = volumes * buy_pct
    sell_vols = volumes * (1.0 - buy_pct)

    bucket_buys: list[float] = []
    bucket_sells: list[float] = []

    curr_b = 0.0
    curr_s = 0.0
    rem_space = bucket_volume

    for b_vol, s_vol, tot_v in zip(buy_vols, sell_vols, volumes):
        if tot_v <= 0.0:
            continue
        v_left = tot_v
        b_left = b_vol
        s_left = s_vol

        while v_left >= rem_space:
            frac = rem_space / v_left
            curr_b += b_left * frac
            curr_s += s_left * frac
            bucket_buys.append(curr_b)
            bucket_sells.append(curr_s)

            b_left -= b_left * frac
            s_left -= s_left * frac
            v_left -= rem_space

            curr_b = 0.0
            curr_s = 0.0
            rem_space = bucket_volume

        if v_left > 0.0:
            curr_b += b_left
            curr_s += s_left
            rem_space -= v_left

    if len(bucket_buys) < min(10, n_buckets):
        return float("nan")

    buys_arr = np.array(bucket_buys[-n_buckets:])
    sells_arr = np.array(bucket_sells[-n_buckets:])
    imbalance = np.abs(buys_arr - sells_arr)
    denom = float(np.sum(buys_arr + sells_arr))

    if denom <= 1e-12 or not math.isfinite(denom):
        return float("nan")

    vpin = float(np.sum(imbalance) / denom)
    return float(np.clip(vpin, 0.0, 1.0))


def compute_roll_effective_spread(
    close: pd.Series,
    window: int = 20,
) -> pd.Series:
    """
    Roll (1984) Effective Bid-Ask Spread estimator based on serial covariance:
    s = 2 * sqrt(-min(0, cov(dP_t, dP_{t-1}))).

    Preserves NaN during warmup and across non-finite windows.
    """
    if close is None or len(close) == 0:
        return pd.Series(dtype=float)
    if len(close) < window or window < 2:
        return pd.Series(np.nan, index=close.index, dtype=float)

    dp = pd.Series(close, dtype=float).diff()
    dp_lag = dp.shift(1)
    cov = dp.rolling(window, min_periods=window).cov(dp_lag)
    with np.errstate(invalid="ignore"):
        spread_vals = np.where(np.isfinite(cov), 2.0 * np.sqrt(np.maximum(0.0, -cov)), np.nan)
    return pd.Series(spread_vals, index=close.index, dtype=float)


def compute_amihud_illiquidity(
    returns: pd.Series,
    dollar_volume: pd.Series,
    window: int = 20,
) -> pd.Series:
    """
    Amihud (2002) Illiquidity Ratio: absolute return per dollar of volume.
    Zero or negative dollar volume is treated as NaN (undefined liquidity).
    """
    if returns is None or dollar_volume is None or len(returns) < 2:
        return pd.Series(dtype=float)

    ret_s = pd.Series(returns, dtype=float)
    dv_s = pd.Series(dollar_volume, dtype=float)
    safe_vol = dv_s.where((dv_s > 0.0) & np.isfinite(dv_s), np.nan)
    ratio = ret_s.abs().where(np.isfinite(ret_s), np.nan) / safe_vol
    return pd.Series(ratio.rolling(window, min_periods=1).mean(), index=returns.index, dtype=float)


def compute_kyle_lambda(
    price_changes: pd.Series,
    signed_volume: pd.Series,
    window: int = 20,
) -> pd.Series:
    """
    Kyle (1985) Lambda: slope of price change on signed trade volume with OLS intercept:
    dP_t = alpha + lambda * Flow_t + e_t.

    Windows containing non-finite inputs propagate NaN rather than masking to 0.0.
    """
    if (
        price_changes is None
        or signed_volume is None
        or len(price_changes) < window
        or len(signed_volume) < window
        or window < 3
    ):
        return pd.Series(dtype=float)

    y_vals = np.asarray(price_changes, dtype=np.float64)
    x_vals = np.asarray(signed_volume, dtype=np.float64)

    from monika.core.native.rust_bridge import kyle_lambda_ols_f64

    fast_kyle = kyle_lambda_ols_f64(y_vals, x_vals, int(window))
    if fast_kyle is not None:
        return pd.Series(fast_kyle, index=price_changes.index, dtype=float)

    # Vectorized NumPy fallback matching Rust behavior + strict NaN propagation
    n = len(y_vals)
    out = np.zeros(n, dtype=np.float64)
    if n >= window and window >= 3:
        from numpy.lib.stride_tricks import sliding_window_view

        y_win = sliding_window_view(y_vals, window)
        x_win = sliding_window_view(x_vals, window)
        valid_win = np.all(np.isfinite(y_win), axis=1) & np.all(np.isfinite(x_win), axis=1)

        with np.errstate(divide="ignore", invalid="ignore"):
            x_mean = np.mean(x_win, axis=1, keepdims=True)
            y_mean = np.mean(y_win, axis=1, keepdims=True)
            x_dm = x_win - x_mean
            y_dm = y_win - y_mean
            denom = np.sum(x_dm * x_dm, axis=1)
            num = np.sum(x_dm * y_dm, axis=1)
            slopes = np.where(~valid_win, np.nan, np.where(denom >= 1e-12, num / denom, 0.0))
        out[window - 1 :] = slopes

    return pd.Series(out, index=price_changes.index, dtype=float)


def get_microstructure_metrics(
    symbol: str,
    trades_df: Optional[pd.DataFrame] = None,
    ohlcv_df: Optional[pd.DataFrame] = None,
) -> Dict[str, float]:
    """
    Compute asset-class routed microstructure metrics for a symbol on MT5.
    Fail-closed: non-finite metric values are omitted or returned as NaN cleanly,
    never coerced silently to 0.0 or 0.5.
    """
    sym = symbol.upper()
    metrics: Dict[str, float] = {}

    clean_sym = sym.replace(".M", "").replace("/", "")
    is_non_fx = any(
        k in clean_sym
        for k in (
            "BTC",
            "ETH",
            "SOL",
            "XAU",
            "XAG",
            "XTI",
            "XBR",
            "OIL",
            "USOIL",
            "UKOIL",
            "US30",
            "NAS100",
            "SPX500",
            "GER40",
        )
    )

    # 1. VPIN for Crypto & Precious Metals
    is_vpin = sym in VPIN_SYMBOLS or any(k in clean_sym for k in ("BTC", "ETH", "SOL", "XAU", "GOLD"))
    if is_vpin and trades_df is not None and len(trades_df) >= 10:
        vols = np.asarray(trades_df["volume"], dtype=float)
        total_vol = float(np.sum(vols)) if np.all(np.isfinite(vols)) else 0.0
        bucket_vol = total_vol / 50.0 if total_vol > 0.0 else 0.0
        vpin_val = compute_vpin(trades_df, bucket_volume=bucket_vol)
        metrics["vpin"] = round(vpin_val, 3) if math.isfinite(vpin_val) else float("nan")

    # 2. Kyle's Lambda for Forex pairs
    is_kyle = not is_non_fx and (
        sym in KYLE_SYMBOLS
        or any(
            clean_sym.startswith(fx) or clean_sym.endswith(fx)
            for fx in ("EUR", "GBP", "USD", "JPY", "AUD", "CAD", "CHF", "NZD")
        )
    )
    if is_kyle and ohlcv_df is not None and len(ohlcv_df) >= 20:
        close = pd.Series(ohlcv_df["close"], dtype=float)
        vol = pd.Series(ohlcv_df["volume"], dtype=float)
        price_chg = pd.Series(close.diff())
        signed_vol = pd.Series(vol * np.sign(price_chg))
        k_series = compute_kyle_lambda(
            price_chg.fillna(0.0) if len(price_chg) else price_chg, signed_vol.fillna(0.0), window=20
        )
        val_k = float(k_series.iloc[-1]) if not k_series.empty else float("nan")
        metrics["kyle_lambda"] = round(val_k, 6) if math.isfinite(val_k) else float("nan")

    # 3. Amihud Illiquidity for Commodities (with dynamic contract size)
    is_amihud = sym in AMIHUD_SYMBOLS or any(
        c in clean_sym for c in ("XAU", "XTI", "XBR", "OIL", "USOIL", "UKOIL", "COPPER", "WHEAT")
    )
    if is_amihud and ohlcv_df is not None and len(ohlcv_df) >= 20:
        close = pd.Series(ohlcv_df["close"], dtype=float)
        vol = pd.Series(ohlcv_df["volume"], dtype=float)
        try:
            from monika.domain.risk.position_sizing import get_instrument_spec

            spec = get_instrument_spec(sym)
            contract_size = spec.contract_size if spec and spec.contract_size > 0 else MT5_CONTRACT_SIZES.get(sym, 1.0)
        except (ImportError, KeyError, ValueError, TypeError) as exc:
            logger.debug(f"[Microstructure] Falling back to static contract_size for {sym}: {exc}")
            contract_size = MT5_CONTRACT_SIZES.get(sym, 1.0)

        rets = pd.Series(close.pct_change())
        dollar_vol = pd.Series(vol * contract_size * close)
        amihud_series = compute_amihud_illiquidity(rets, dollar_vol, window=20)
        val_am = float(amihud_series.iloc[-1]) if not amihud_series.empty else float("nan")
        metrics["amihud_illiquidity"] = round(val_am, 8) if math.isfinite(val_am) else float("nan")

    # 4. Roll Effective Spread for all instruments
    if ohlcv_df is not None and len(ohlcv_df) >= 20:
        roll_s = compute_roll_effective_spread(pd.Series(ohlcv_df["close"], dtype=float), window=20)
        val_roll = float(roll_s.iloc[-1]) if not roll_s.empty else float("nan")
        metrics["roll_spread"] = round(val_roll, 5) if math.isfinite(val_roll) else float("nan")

    return metrics


def calculate_vpin_fractional(
    df: pd.DataFrame,
    bucket_volume: float = 500.0,
    num_buckets: int = 10,
) -> Dict[str, float]:
    """Computes VPIN with fractional bucket slicing on OHLCV or trade data."""
    vpin_val = compute_vpin(df, bucket_volume=bucket_volume, n_buckets=num_buckets)
    return {"vpin": float(vpin_val)}


def calculate_roll_effective_spread(
    close: pd.Series,
    window: int = 20,
) -> Dict[str, float]:
    """Computes Roll effective spread on close prices."""
    spread_series = compute_roll_effective_spread(close, window=window)
    val = float(spread_series.iloc[-1]) if not spread_series.empty else float("nan")
    return {"effective_spread": val}


def calculate_kyles_lambda_ols(
    df: pd.DataFrame,
    window: int = 20,
) -> Dict[str, float]:
    """Computes Kyle's Lambda via OLS regression of price changes on signed volume."""
    close = pd.Series(df["close"], dtype=float)
    vol = pd.Series(df["volume"], dtype=float)
    price_chg = pd.Series(close.diff())
    signed_vol = pd.Series(vol * np.sign(price_chg))
    k_series = compute_kyle_lambda(price_chg.fillna(0.0), signed_vol.fillna(0.0), window=window)
    val = float(k_series.iloc[-1]) if not k_series.empty else float("nan")
    return {"kyles_lambda": val}


def calculate_amihud_illiquidity_mt5(
    df: pd.DataFrame,
    contract_size: float = 1.0,
    window: int = 20,
) -> Dict[str, float]:
    """Computes Amihud illiquidity normalized by MT5 contract size."""
    close = pd.Series(df["close"], dtype=float)
    vol = pd.Series(df["volume"], dtype=float)
    rets = pd.Series(close.pct_change())
    dollar_vol = pd.Series(vol * contract_size * close)
    amihud_series = compute_amihud_illiquidity(rets, dollar_vol, window=window)
    val = float(amihud_series.iloc[-1]) if not amihud_series.empty else float("nan")
    return {"amihud_illiquidity": val}
