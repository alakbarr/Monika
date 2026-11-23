# ==============================================================================
# File: scripts/empirical_alpha/evaluator.py
# High-speed precomputed indicator engine and vectorized trade simulator
# ==============================================================================

import math
from pathlib import Path
import sys
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
_SRC_DIR = _REPO_ROOT / "src"
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from monika.application.backtest.outcome_evaluator import ASSET_FRICTION_PROFILE
from monika.domain.indicators.classic import (
    compute_atr as _canonical_atr,
    compute_bollinger_bands as _canonical_bb,
    compute_macd as _canonical_macd,
    compute_moving_averages as _canonical_mas,
    compute_rsi as _canonical_rsi,
    compute_stochastic as _canonical_stoch,
)
from monika.domain.ports.runtime_ports import get_pip_size as _canonical_get_pip_size


def get_pip_size(symbol: str) -> float:
    return float(_canonical_get_pip_size(symbol))


def calculate_atr(highs: np.ndarray, lows: np.ndarray, closes: np.ndarray, period: int = 14) -> np.ndarray:
    if len(closes) == 0:
        return np.zeros(0, dtype=float)
    s = _canonical_atr(
        pd.Series(highs, dtype=float), pd.Series(lows, dtype=float), pd.Series(closes, dtype=float), period=period
    )
    return s.bfill().fillna(0.0).to_numpy(dtype=float)


def calculate_ema(data: np.ndarray, period: int) -> np.ndarray:
    if len(data) == 0:
        return np.zeros(0, dtype=float)
    mas = _canonical_mas(pd.Series(data, dtype=float), sma_periods=(), ema_periods=(period,))
    s = mas.get(f"EMA_{period}", pd.Series(data, dtype=float))
    return s.bfill().fillna(pd.Series(data, dtype=float)).to_numpy(dtype=float)


def calculate_sma(data: np.ndarray, period: int) -> np.ndarray:
    if len(data) == 0:
        return np.zeros(0, dtype=float)
    mas = _canonical_mas(pd.Series(data, dtype=float), sma_periods=(period,), ema_periods=())
    s = mas.get(f"SMA_{period}", pd.Series(data, dtype=float))
    return s.bfill().fillna(pd.Series(data, dtype=float)).to_numpy(dtype=float)


def calculate_rsi(closes: np.ndarray, period: int = 14) -> np.ndarray:
    if len(closes) == 0:
        return np.zeros(0, dtype=float)
    s = _canonical_rsi(pd.Series(closes, dtype=float), period=period)
    return s.fillna(50.0).to_numpy(dtype=float)


def calculate_bollinger_bands(
    closes: np.ndarray, period: int = 20, num_std: float = 2.0
) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    if len(closes) == 0:
        empty = np.zeros(0, dtype=float)
        return empty, empty, empty
    s_close = pd.Series(closes, dtype=float)
    up, mid, low, _, _ = _canonical_bb(s_close, period=period, std_dev=num_std)
    return (
        up.fillna(s_close).to_numpy(dtype=float),
        mid.fillna(s_close).to_numpy(dtype=float),
        low.fillna(s_close).to_numpy(dtype=float),
    )


def calculate_keltner_channels(
    highs: np.ndarray, lows: np.ndarray, closes: np.ndarray, period: int = 20, atr_mult: float = 1.5
) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    mid = calculate_ema(closes, period)
    atr = calculate_atr(highs, lows, closes, period)
    upper = mid + atr_mult * atr
    lower = mid - atr_mult * atr
    return upper, mid, lower


def calculate_vwap(
    highs: np.ndarray,
    lows: np.ndarray,
    closes: np.ndarray,
    volumes: np.ndarray,
    datetimes: pd.DatetimeIndex,
) -> np.ndarray:
    n = len(closes)
    typical_price = (highs + lows + closes) / 3.0
    vwap = np.zeros(n, dtype=float)
    cum_pv = 0.0
    cum_vol = 0.0
    current_day = -1
    for i in range(n):
        day = datetimes[i].day
        if day != current_day:
            cum_pv = 0.0
            cum_vol = 0.0
            current_day = day
        vol = float(volumes[i]) if volumes[i] > 0 else 0.0
        cum_pv += typical_price[i] * vol
        cum_vol += vol
        vwap[i] = cum_pv / cum_vol if cum_vol > 0 else float(typical_price[i])
    return vwap


def calculate_macd(
    closes: np.ndarray, fast: int = 12, slow: int = 26, signal: int = 9
) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    if len(closes) == 0:
        empty = np.zeros(0, dtype=float)
        return empty, empty, empty
    m_line, s_line, hist = _canonical_macd(pd.Series(closes, dtype=float), fast=fast, slow=slow, signal=signal)
    return (
        m_line.fillna(0.0).to_numpy(dtype=float),
        s_line.fillna(0.0).to_numpy(dtype=float),
        hist.fillna(0.0).to_numpy(dtype=float),
    )


def calculate_stochastic(
    highs: np.ndarray, lows: np.ndarray, closes: np.ndarray, k_period: int = 14, d_period: int = 3
) -> Tuple[np.ndarray, np.ndarray]:
    if len(closes) == 0:
        empty = np.zeros(0, dtype=float)
        return empty, empty
    k_s, d_s = _canonical_stoch(
        pd.Series(highs, dtype=float),
        pd.Series(lows, dtype=float),
        pd.Series(closes, dtype=float),
        k_period=k_period,
        d_period=d_period,
    )
    return k_s.fillna(50.0).to_numpy(dtype=float), d_s.fillna(50.0).to_numpy(dtype=float)


class EmpiricalEvaluator:
    """Precomputes indicators across multiple time horizons and executes zero-lookahead backtests."""

    def __init__(self, symbol: str, df: pd.DataFrame):
        self.symbol = symbol.upper()
        self.df = df
        self.n = len(df)
        self.closes = df["close"].values
        self.highs = df["high"].values
        self.lows = df["low"].values
        self.opens = df["open"].values
        self.volumes = df["tick_volume"].values.astype(float)
        self.datetimes = pd.DatetimeIndex(pd.to_datetime(df["time"], unit="s", utc=True))
        self.hours = self.datetimes.hour
        self.days = self.datetimes.dayofweek

        # Volatility & ATR
        self.atr14 = calculate_atr(self.highs, self.lows, self.closes, 14)
        self.atr20 = calculate_atr(self.highs, self.lows, self.closes, 20)

        # EMAs
        self.ema5 = calculate_ema(self.closes, 5)
        self.ema8 = calculate_ema(self.closes, 8)
        self.ema9 = calculate_ema(self.closes, 9)
        self.ema10 = calculate_ema(self.closes, 10)
        self.ema13 = calculate_ema(self.closes, 13)
        self.ema15 = calculate_ema(self.closes, 15)
        self.ema20 = calculate_ema(self.closes, 20)
        self.ema21 = calculate_ema(self.closes, 21)
        self.ema25 = calculate_ema(self.closes, 25)
        self.ema34 = calculate_ema(self.closes, 34)
        self.ema40 = calculate_ema(self.closes, 40)
        self.ema50 = calculate_ema(self.closes, 50)
        self.ema55 = calculate_ema(self.closes, 55)
        self.ema60 = calculate_ema(self.closes, 60)
        self.ema80 = calculate_ema(self.closes, 80)
        self.ema100 = calculate_ema(self.closes, 100)
        self.ema120 = calculate_ema(self.closes, 120)
        self.ema200 = calculate_ema(self.closes, 200)

        # SMAs
        self.sma20 = calculate_sma(self.closes, 20)
        self.sma50 = calculate_sma(self.closes, 50)
        self.sma200 = calculate_sma(self.closes, 200)
        self.vol_ma20 = calculate_sma(self.volumes, 20)

        # RSIs
        self.rsi5 = calculate_rsi(self.closes, 5)
        self.rsi7 = calculate_rsi(self.closes, 7)
        self.rsi9 = calculate_rsi(self.closes, 9)
        self.rsi10 = calculate_rsi(self.closes, 10)
        self.rsi12 = calculate_rsi(self.closes, 12)
        self.rsi14 = calculate_rsi(self.closes, 14)
        self.rsi18 = calculate_rsi(self.closes, 18)
        self.rsi21 = calculate_rsi(self.closes, 21)

        # Stochastics
        self.stoch5_k, self.stoch5_d = calculate_stochastic(self.highs, self.lows, self.closes, 5, 3)
        self.stoch8_k, self.stoch8_d = calculate_stochastic(self.highs, self.lows, self.closes, 8, 3)
        self.stoch10_k, self.stoch10_d = calculate_stochastic(self.highs, self.lows, self.closes, 10, 3)
        self.stoch_k, self.stoch_d = calculate_stochastic(self.highs, self.lows, self.closes, 14, 3)
        self.stoch21_k, self.stoch21_d = calculate_stochastic(self.highs, self.lows, self.closes, 21, 5)

        # Bollinger Bands
        self.bb14_up, _, self.bb14_low = calculate_bollinger_bands(self.closes, 14, 2.0)
        self.bb15_up, _, self.bb15_low = calculate_bollinger_bands(self.closes, 20, 1.5)
        self.bb_upper, self.bb_mid, self.bb_lower = calculate_bollinger_bands(self.closes, 20, 2.0)
        self.bb25_up, _, self.bb25_low = calculate_bollinger_bands(self.closes, 20, 2.5)
        self.bb28_up, _, self.bb28_low = calculate_bollinger_bands(self.closes, 28, 2.0)

        # Keltner & VWAP & MACD
        self.kelt_upper, self.kelt_mid, self.kelt_lower = calculate_keltner_channels(
            self.highs, self.lows, self.closes, 20, 1.5
        )
        self.vwap = calculate_vwap(self.highs, self.lows, self.closes, self.volumes, self.datetimes)
        self.macd_line, self.macd_sig, self.macd_hist = calculate_macd(self.closes, 12, 26, 9)

        # HTF Resampled EMA (H4 ~ 4 bars)
        self.h4_ema50 = calculate_ema(self.closes, 50 * 4)
        self.h4_ema200 = calculate_ema(self.closes, 200 * 4)

        # Rolling Swings
        for p in (4, 5, 6, 7, 8, 9, 10, 12, 14, 15, 18, 20, 24, 25, 30, 36, 48, 60):
            sh = np.zeros(self.n)
            sl = np.zeros(self.n)
            for i in range(p + 2, self.n):
                sh[i] = np.max(self.highs[i - p : i - 1])
                sl[i] = np.min(self.lows[i - p : i - 1])
            setattr(self, f"swing_high{p}", sh)
            setattr(self, f"swing_low{p}", sl)

        # Donchian Channels
        for p in (4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 18, 20, 22, 24, 28, 36):
            dh = np.zeros(self.n)
            dl = np.zeros(self.n)
            for i in range(p, self.n):
                dh[i] = np.max(self.highs[i - p : i])
                dl[i] = np.min(self.lows[i - p : i])
            setattr(self, f"donch{p}_high", dh)
            setattr(self, f"donch{p}_low", dl)

        self.donch_upper = self.donch24_high
        self.donch_lower = self.donch24_low

        # Friction profile
        self.pip_size = get_pip_size(self.symbol)
        f_info = ASSET_FRICTION_PROFILE.get(self.symbol, {"spread_pips": 1.5, "slippage_pips": 0.5})
        self.spread_cost = f_info.get("spread_pips", 1.5) * self.pip_size
        self.slippage_cost = f_info.get("slippage_pips", 0.5) * self.pip_size

    def fast_simulate(
        self, raw_signals: List[Optional[str]], sl_mult: float, tp_mult: float, max_hold: int
    ) -> Dict[str, Any]:
        """Ultra-fast trade simulator over precomputed raw signals."""
        trade_returns = []
        trades = []
        i = 60
        n = self.n
        opens = self.opens
        highs = self.highs
        lows = self.lows
        closes = self.closes
        atr14 = self.atr14
        pip_size = self.pip_size
        spread_cost = self.spread_cost
        slippage_cost = self.slippage_cost

        while i < n - 5:
            direction = raw_signals[i]
            if direction is None:
                i += 1
                continue

            fill_bar = i + 1
            if fill_bar >= n:
                break

            base_open = opens[fill_bar]
            atr = max(atr14[i], pip_size * 5.0)
            sl_dist = sl_mult * atr
            tp_dist = tp_mult * atr

            if direction == "buy":
                entry_price = base_open + (spread_cost / 2.0) + slippage_cost
                sl = entry_price - sl_dist
                tp = entry_price + tp_dist
            else:
                entry_price = base_open - (spread_cost / 2.0) - slippage_cost
                sl = entry_price + sl_dist
                tp = entry_price - tp_dist

            exit_price = entry_price
            bars_held = 0
            max_eval = min(fill_bar + max_hold, n)

            for f in range(fill_bar, max_eval):
                bars_held += 1
                f_open = opens[f]
                f_high = highs[f]
                f_low = lows[f]

                if direction == "buy":
                    if f_open <= sl:
                        exit_price = f_open - slippage_cost
                        break
                    if f_low <= sl and f_high >= tp:
                        exit_price = sl - slippage_cost
                        break
                    elif f_low <= sl:
                        exit_price = sl - slippage_cost
                        break
                    elif f_high >= tp:
                        exit_price = tp
                        break
                else:
                    if f_open >= sl:
                        exit_price = f_open + slippage_cost
                        break
                    if f_high >= sl and f_low <= tp:
                        exit_price = sl + slippage_cost
                        break
                    elif f_high >= sl:
                        exit_price = sl + slippage_cost
                        break
                    elif f_low <= tp:
                        exit_price = tp
                        break
            else:
                exit_price = closes[max_eval - 1]

            price_diff = (exit_price - entry_price) if direction == "buy" else (entry_price - exit_price)
            risk_dist = abs(entry_price - sl)
            r_mult = price_diff / risk_dist if risk_dist > 1e-7 else 0.0
            trade_returns.append(r_mult * 0.01)
            trades.append({"direction": direction, "r_mult": r_mult, "bars_held": bars_held})
            i = fill_bar + max(1, bars_held)

        return self._compute_metrics(trade_returns, trades)

    def _compute_metrics(self, trade_returns: List[float], trades: List[Dict[str, Any]]) -> Dict[str, Any]:
        if not trade_returns:
            return {
                "total_trades": 0,
                "win_rate_pct": 0.0,
                "profit_factor": 0.0,
                "sharpe_ratio": 0.0,
                "max_drawdown_pct": 0.0,
                "total_pnl_pct": 0.0,
                "trades": [],
            }

        wins = [r for r in trade_returns if r > 0]
        losses = [r for r in trade_returns if r < 0]
        win_rate = (len(wins) / len(trade_returns)) * 100.0

        gross_profit = sum(wins)
        gross_loss = abs(sum(losses))
        profit_factor = round(gross_profit / gross_loss, 2) if gross_loss > 1e-7 else (3.0 if gross_profit > 0 else 0.0)

        # Cumulative equity curve & Max Drawdown
        cum_ret = 1.0
        peak = 1.0
        max_dd = 0.0
        for r in trade_returns:
            cum_ret *= 1.0 + r
            if cum_ret > peak:
                peak = cum_ret
            dd = (peak - cum_ret) / peak
            if dd > max_dd:
                max_dd = dd

        total_pnl_pct = round((cum_ret - 1.0) * 100.0, 1)
        max_drawdown_pct = round(max_dd * 100.0, 1)

        # Sharpe Ratio (annualized for H1 ~ 6000 bars/year)
        arr = np.array(trade_returns)
        mean_r = np.mean(arr)
        std_r = np.std(arr)
        # Annualized Sharpe ratio based on actual trade frequency across calendar span
        total_days = 252.0
        if len(self.df) > 1 and "time" in self.df.columns:
            try:
                t0 = pd.to_datetime(self.df["time"].iloc[0])
                t1 = pd.to_datetime(self.df["time"].iloc[-1])
                diff_days = (t1 - t0).total_seconds() / 86400.0
                if diff_days >= 30:
                    total_days = diff_days
            except Exception:
                pass

        annual_factor = (len(trade_returns) / (total_days / 365.25)) if total_days > 0 else 252.0
        sharpe = round(float((mean_r / std_r) * math.sqrt(max(1.0, annual_factor))), 2) if std_r > 1e-7 else 0.0

        return {
            "total_trades": len(trade_returns),
            "win_rate_pct": round(win_rate, 1),
            "profit_factor": profit_factor,
            "sharpe_ratio": sharpe,
            "max_drawdown_pct": max_drawdown_pct,
            "total_pnl_pct": total_pnl_pct,
            "trades": trades,
        }
