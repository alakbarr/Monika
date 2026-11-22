import os
import sys
import math
from typing import Any, Optional
import numpy as np
import pandas as pd
from scipy import stats
import MetaTrader5 as mt5

BASE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SRC_DIR = os.path.join(BASE_DIR, "src")
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

from monika.application.backtest.outcome_evaluator import ASSET_FRICTION_PROFILE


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


def calculate_vwap(
    highs: np.ndarray, lows: np.ndarray, closes: np.ndarray, volumes: np.ndarray, dts: pd.DatetimeIndex
) -> np.ndarray:
    n = len(closes)
    vwap = np.zeros(n)
    cum_vol = 0.0
    cum_pv = 0.0
    current_day = None
    for i in range(n):
        day = dts[i].date()
        if day != current_day:
            current_day = day
            cum_vol = 0.0
            cum_pv = 0.0
        typical_price = (highs[i] + lows[i] + closes[i]) / 3.0
        v = max(1.0, volumes[i])
        cum_vol += v
        cum_pv += typical_price * v
        vwap[i] = cum_pv / cum_vol
    return vwap


def simulate_advanced(
    symbol: str,
    opens: np.ndarray,
    highs: np.ndarray,
    lows: np.ndarray,
    closes: np.ndarray,
    atr14: np.ndarray,
    signals: list[Optional[str]],
    sl_mult: float,
    tp_mult: float,
    max_hold: int,
    trailing_trigger: float = 0.0,  # in R (e.g. at +1.0R, move SL to breakeven)
    trailing_atr: float = 0.0,  # trail by X ATR
) -> dict[str, Any]:
    n = len(closes)
    pip_size = get_pip_size(symbol)
    f_info = ASSET_FRICTION_PROFILE.get(symbol, {"spread_pips": 1.5, "slippage_pips": 0.5})
    spread_cost = f_info.get("spread_pips", 1.5) * pip_size
    slippage_cost = f_info.get("slippage_pips", 0.5) * pip_size

    trade_returns = []
    i = 50

    while i < n - 5:
        dir_ = signals[i]
        if not dir_:
            i += 1
            continue

        fill_bar = i + 1
        if fill_bar >= n:
            break

        base_open = opens[fill_bar]
        atr = max(atr14[i], pip_size * 5.0)
        sl_dist = sl_mult * atr
        tp_dist = tp_mult * atr if tp_mult > 0 else 999999.0

        if dir_ == "buy":
            entry = base_open + (spread_cost / 2.0) + slippage_cost
            sl = entry - sl_dist
            tp = entry + tp_dist
        else:
            entry = base_open - (spread_cost / 2.0) - slippage_cost
            sl = entry + sl_dist
            tp = entry - tp_dist

        initial_risk = abs(entry - sl)
        exit_p = entry
        bars = 0
        max_eval = min(fill_bar + max_hold, n)

        for f in range(fill_bar, max_eval):
            bars += 1
            fo, fh, fl = opens[f], highs[f], lows[f]

            # Trailing stop / Breakeven logic
            if trailing_trigger > 0.0:
                current_unrealized_r = ((fh - entry) if dir_ == "buy" else (entry - fl)) / initial_risk
                if current_unrealized_r >= trailing_trigger:
                    # Move stop to breakeven
                    if dir_ == "buy":
                        sl = max(sl, entry + slippage_cost)
                    else:
                        sl = min(sl, entry - slippage_cost)

            if dir_ == "buy":
                if fo <= sl or fl <= sl:
                    exit_p = sl - slippage_cost
                    break
                elif fh >= tp:
                    exit_p = tp
                    break
            else:
                if fo >= sl or fh >= sl:
                    exit_p = sl + slippage_cost
                    break
                elif fl <= tp:
                    exit_p = tp
                    break
        else:
            exit_p = closes[max_eval - 1]

        diff = (exit_p - entry) if dir_ == "buy" else (entry - exit_p)
        r_mult = diff / initial_risk if initial_risk > 1e-7 else 0.0
        trade_returns.append(r_mult * 0.01)
        i = fill_bar + max(1, bars)

    if not trade_returns:
        return {
            "total_trades": 0,
            "profit_factor": 0.0,
            "win_rate_pct": 0.0,
            "t_stat": 0.0,
            "max_drawdown_pct": 0.0,
            "pnl_pct": 0.0,
        }

    total = len(trade_returns)
    wins = [r for r in trade_returns if r > 0.0]
    losses = [r for r in trade_returns if r < 0.0]
    sum_w = sum(wins)
    sum_l = abs(sum(losses))
    pf = round(sum_w / sum_l, 2) if sum_l > 1e-9 else 10.0
    wr = round((len(wins) / total) * 100.0, 1)

    mean_r = float(np.mean(trade_returns))
    std_r = float(np.std(trade_returns, ddof=1)) if total > 1 else 1e-6
    t_stat = round((mean_r / (std_r / math.sqrt(total))), 2) if std_r > 1e-9 else 0.0

    eq = 1.0
    peak = 1.0
    max_dd = 0.0
    for r in trade_returns:
        eq *= 1.0 + r
        if eq > peak:
            peak = eq
        dd = ((peak - eq) / peak) * 100.0
        if dd > max_dd:
            max_dd = dd

    pnl = round((eq - 1.0) * 100.0, 1)
    return {
        "total_trades": total,
        "profit_factor": pf,
        "win_rate_pct": wr,
        "t_stat": t_stat,
        "max_drawdown_pct": round(max_dd, 1),
        "pnl_pct": pnl,
    }


def search_all_assets():
    if not mt5.initialize():
        print("MT5 Failed")
        return

    symbols = ["EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "XAUUSD", "XTIUSD", "XBRUSD", "BTCUSD"]

    print("=" * 115)
    print("INSTITUTIONAL ASYMMETRIC EDGE SEARCH ACROSS 2.4 YEARS (15,000 H1 BARS)")
    print("=" * 115)

    all_viable = []

    for sym in symbols:
        rates = mt5.copy_rates_from_pos(sym, mt5.TIMEFRAME_H1, 0, 15000)
        df = pd.DataFrame(rates)
        n = len(df)
        closes = df["close"].values
        highs = df["high"].values
        lows = df["low"].values
        opens = df["open"].values
        vols = df["tick_volume"].values.astype(float)
        dts = pd.DatetimeIndex(pd.to_datetime(df["time"], unit="s", utc=True))
        hours = dts.hour

        atr14 = calculate_atr(highs, lows, closes, 14)
        ema20 = calculate_ema(closes, 20)
        ema50 = calculate_ema(closes, 50)
        ema200 = calculate_ema(closes, 200)
        vwap = calculate_vwap(highs, lows, closes, vols, dts)

        # Previous Day High / Low
        pdh = np.zeros(n)
        pdl = np.zeros(n)
        for i in range(24, n):
            # Prior 24 hours
            pdh[i] = np.max(highs[i - 24 : i])
            pdl[i] = np.min(lows[i - 24 : i])

        # Rolling 48-bar Donchian (2 days)
        donch48_h = np.zeros(n)
        donch48_l = np.zeros(n)
        for i in range(48, n):
            donch48_h[i] = np.max(highs[i - 48 : i])
            donch48_l[i] = np.min(lows[i - 48 : i])

        setups = {}

        # Alpha 1: 48h Donchian Breakout + EMA200 Trend Filter (Pure CTA Trend Following with Breakeven at 1.0R)
        sig_donchian = [None] * n
        for i in range(50, n):
            if closes[i] > donch48_h[i] and closes[i] > ema200[i]:
                sig_donchian[i] = "buy"
            elif closes[i] < donch48_l[i] and closes[i] < ema200[i]:
                sig_donchian[i] = "sell"
        setups["Donchian_Trend_BE1R"] = (sig_donchian, 1.2, 2.5, 36, 1.0)

        # Alpha 2: Daily Liquidity Sweep (Sweep PDH/PDL during London/NY + Reversal Wick)
        sig_sweep = [None] * n
        for i in range(50, n):
            if hours[i] in (7, 8, 9, 13, 14, 15):
                # Bullish sweep: dipped below PDL, closed back above PDL, green candle
                if lows[i] < pdl[i] and closes[i] > pdl[i] and closes[i] > opens[i]:
                    sig_sweep[i] = "buy"
                # Bearish sweep: spiked above PDH, closed back below PDH, red candle
                elif highs[i] > pdh[i] and closes[i] < pdh[i] and closes[i] < opens[i]:
                    sig_sweep[i] = "sell"
        setups["Daily_Liquidity_Sweep"] = (sig_sweep, 1.0, 1.8, 16, 0.8)

        # Alpha 3: Multi-Day VWAP Reversion (Stretched >= 2.0 ATR, RSI extreme, fast time exit)
        sig_vwap = [None] * n
        for i in range(50, n):
            dist = (closes[i] - vwap[i]) / atr14[i]
            if dist <= -2.0 and closes[i] > opens[i]:
                sig_vwap[i] = "buy"
            elif dist >= 2.0 and closes[i] < opens[i]:
                sig_vwap[i] = "sell"
        setups["VWAP_Exhaustion_Fast"] = (sig_vwap, 1.0, 1.5, 10, 0.0)

        # Alpha 4: London Momentum Expansion (07:00-09:00 UTC) with trailing breakeven
        sig_london = [None] * n
        for i in range(50, n):
            if hours[i] in (7, 8):
                ah = np.max(highs[i - 7 : i])
                al = np.min(lows[i - 7 : i])
                if closes[i] > ah and closes[i] > opens[i] and closes[i] > ema50[i]:
                    sig_london[i] = "buy"
                elif closes[i] < al and closes[i] < opens[i] and closes[i] < ema50[i]:
                    sig_london[i] = "sell"
        setups["London_Expansion_BE1R"] = (sig_london, 1.2, 2.4, 24, 1.0)

        # Alpha 5: Trend Pullback to EMA50 + Breakeven
        sig_pullback = [None] * n
        for i in range(50, n):
            if closes[i] > ema200[i]:
                if lows[i] <= ema50[i] and closes[i] > ema50[i] and closes[i] > opens[i]:
                    sig_pullback[i] = "buy"
            elif closes[i] < ema200[i]:
                if highs[i] >= ema50[i] and closes[i] < ema50[i] and closes[i] < opens[i]:
                    sig_pullback[i] = "sell"
        setups["EMA50_Pullback_BE1R"] = (sig_pullback, 1.2, 2.2, 24, 1.0)

        print(f"\n[{sym:7}] Across 15,000 H1 Bars (2.4 Years, 2024 to 2026):")
        for sname, (sigs, sl, tp, hold, be) in setups.items():
            m = simulate_advanced(sym, opens, highs, lows, closes, atr14, sigs, sl, tp, hold, trailing_trigger=be)
            flag = "[PROFITABLE]" if m["profit_factor"] >= 1.20 and m["total_trades"] >= 30 else "            "
            if m["profit_factor"] >= 1.20 and m["total_trades"] >= 30:
                all_viable.append((sym, sname, m))
            print(
                f"  {flag} {sname:24}: N={m['total_trades']:3d} | WR={m['win_rate_pct']:4.1f}% | PF={m['profit_factor']:4.2f} | t={m['t_stat']:4.2f} | DD={m['max_drawdown_pct']:4.1f}% | PnL={m['pnl_pct']:+5.1f}%"
            )

    mt5.shutdown()

    print("\n" + "=" * 115)
    print(f"TOTAL ROBUST INSTITUTIONAL STRATEGIES FOUND (PF >= 1.20, N >= 30 across 2.4y): {len(all_viable)}")
    for sym, sname, m in all_viable:
        print(
            f"  * [{sym:7}] {sname:24}: N={m['total_trades']:3d} trades, PF={m['profit_factor']:4.2f}, WinRate={m['win_rate_pct']:4.1f}%, t-stat={m['t_stat']:4.2f}, PnL={m['pnl_pct']:+5.1f}%"
        )
    print("=" * 115)


if __name__ == "__main__":
    search_all_assets()
