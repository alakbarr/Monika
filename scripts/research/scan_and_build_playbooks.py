"""
Institutional Alpha Scanner & Playbook Generator for Monika.

Connects to MT5, downloads 4,500 H1 bars for each target asset,
evaluates a wide library of quantitative setups under strict zero-lookahead
and realistic broker friction, and extracts at least 15 verified playbooks
per asset with genuine positive statistical edge (PF >= 1.08, Sharpe >= 0.50, DD <= 15%).
"""

import os
import sys
import math
import json
import hashlib
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Dict, List, Any, Optional, Tuple

import numpy as np
import pandas as pd

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR / "src"))

import MetaTrader5 as mt5

from monika.application.backtest.outcome_evaluator import ASSET_FRICTION_PROFILE
from monika.application.skills.trading_skill_linter import TradingSkillLinter
from monika.application.analysis.memory.playbook_linter import PlaybookLinter
from monika.application.analysis.memory.playbook_ledger import PlaybookLedger, PlaybookMetadata, PlaybookState

PLAYBOOKS_DIR = ROOT_DIR / "skills" / "trading" / "playbooks"
PLAYBOOKS_DIR.mkdir(parents=True, exist_ok=True)


def get_pip_size(symbol: str) -> float:
    sym = symbol.upper()
    if any(c in sym for c in ("JPY", "XAU", "XTI", "XBR")):
        return 0.01
    elif any(c in sym for c in ("BTC", "ETH", "SOL")):
        return 1.0
    else:
        return 0.0001


def calculate_atr(highs: np.ndarray, lows: np.ndarray, closes: np.ndarray, period: int = 14) -> np.ndarray:
    n = len(closes)
    atr = np.zeros(n)
    if n < 2:
        return atr
    tr = np.zeros(n)
    tr[0] = highs[0] - lows[0]
    for i in range(1, n):
        tr[i] = max(highs[i] - lows[i], abs(highs[i] - closes[i - 1]), abs(lows[i] - closes[i - 1]))
    if n < period:
        atr[:] = np.mean(tr)
        return atr
    atr[period - 1] = np.mean(tr[:period])
    alpha = 1.0 / period
    for i in range(period, n):
        atr[i] = alpha * tr[i] + (1.0 - alpha) * atr[i - 1]
    return atr


def calculate_ema(data: np.ndarray, period: int) -> np.ndarray:
    n = len(data)
    ema = np.zeros(n)
    if n < period:
        ema[:] = data
        return ema
    ema[period - 1] = np.mean(data[:period])
    alpha = 2.0 / (period + 1.0)
    for i in range(period, n):
        ema[i] = alpha * data[i] + (1.0 - alpha) * ema[i - 1]
    return ema


def calculate_sma(data: np.ndarray, period: int) -> np.ndarray:
    n = len(data)
    sma = np.zeros(n)
    if n < period:
        sma[:] = data
        return sma
    csum = np.cumsum(np.insert(data, 0, 0))
    sma[period - 1 :] = (csum[period:] - csum[:-period]) / float(period)
    sma[: period - 1] = data[: period - 1]
    return sma


def calculate_rsi(closes: np.ndarray, period: int = 14) -> np.ndarray:
    n = len(closes)
    rsi = np.full(n, 50.0)
    if n <= period:
        return rsi
    deltas = np.diff(closes)
    gains = np.where(deltas > 0, deltas, 0.0)
    losses = np.where(deltas < 0, -deltas, 0.0)
    avg_gain = np.mean(gains[:period])
    avg_loss = np.mean(losses[:period])
    if avg_loss == 0:
        rsi[period] = 100.0
    else:
        rs = avg_gain / avg_loss
        rsi[period] = 100.0 - (100.0 / (1.0 + rs))
    for i in range(period + 1, n):
        d_idx = i - 1
        avg_gain = (avg_gain * (period - 1) + gains[d_idx]) / period
        avg_loss = (avg_loss * (period - 1) + losses[d_idx]) / period
        if avg_loss == 0:
            rsi[i] = 100.0
        else:
            rs = avg_gain / avg_loss
            rsi[i] = 100.0 - (100.0 / (1.0 + rs))
    return rsi


def calculate_bollinger_bands(
    closes: np.ndarray, period: int = 20, num_std: float = 2.0
) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    mid = calculate_sma(closes, period)
    n = len(closes)
    upper = np.zeros(n)
    lower = np.zeros(n)
    for i in range(period - 1, n):
        std = np.std(closes[i - period + 1 : i + 1])
        upper[i] = mid[i] + num_std * std
        lower[i] = mid[i] - num_std * std
    upper[: period - 1] = closes[: period - 1]
    lower[: period - 1] = closes[: period - 1]
    return upper, mid, lower


def calculate_keltner(
    highs: np.ndarray, lows: np.ndarray, closes: np.ndarray, period: int = 20, mult: float = 1.5
) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    mid = calculate_ema(closes, period)
    atr = calculate_atr(highs, lows, closes, period)
    return mid + mult * atr, mid, mid - mult * atr


def calculate_vwap(
    highs: np.ndarray, lows: np.ndarray, closes: np.ndarray, volumes: np.ndarray, datetimes: pd.DatetimeIndex
) -> np.ndarray:
    n = len(closes)
    vwap = np.zeros(n)
    cum_vol = 0.0
    cum_pv = 0.0
    current_day = None
    for i in range(n):
        day = datetimes[i].date()
        if day != current_day:
            current_day = day
            cum_vol = 0.0
            cum_pv = 0.0
        typical = (highs[i] + lows[i] + closes[i]) / 3.0
        v = max(1.0, volumes[i])
        cum_vol += v
        cum_pv += typical * v
        vwap[i] = cum_pv / cum_vol
    return vwap


if __name__ == "__main__":
    print(
        "[DEPRECATED] scripts/scan_and_build_playbooks.py has been superseded by scripts/build_empirical_playbooks.py."
    )
    print("Please use: python scripts/build_empirical_playbooks.py")
