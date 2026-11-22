import os
import sys
import math
from typing import Any, Optional
import numpy as np
import pandas as pd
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


def simulate(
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
        tp_dist = tp_mult * atr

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


def test_native():
    if not mt5.initialize():
        print("MT5 Failed")
        return

    # 1. TEST BTCUSD WITH WIDE ASYMMETRIC STOPS
    print("\n--- Testing BTCUSD Macro Trend Following ---")
    r_btc = mt5.copy_rates_from_pos("BTCUSD", mt5.TIMEFRAME_H1, 0, 15000)
    df_btc = pd.DataFrame(r_btc)
    n_btc = len(df_btc)
    c_btc = df_btc["close"].values
    h_btc = df_btc["high"].values
    l_btc = df_btc["low"].values
    o_btc = df_btc["open"].values
    atr_btc = calculate_atr(h_btc, l_btc, c_btc, 14)
    ema50_btc = calculate_ema(c_btc, 50)
    ema200_btc = calculate_ema(c_btc, 200)

    # 72-hour Donchian Breakout with EMA200 Filter
    sig_btc = [None] * n_btc
    for i in range(75, n_btc):
        d72_h = np.max(h_btc[i - 72 : i])
        d72_l = np.min(l_btc[i - 72 : i])
        if c_btc[i] > d72_h and c_btc[i] > ema200_btc[i]:
            sig_btc[i] = "buy"
        elif c_btc[i] < d72_l and c_btc[i] < ema200_btc[i]:
            sig_btc[i] = "sell"

    for sl, tp, hold in [(1.5, 3.5, 48), (2.0, 4.0, 60), (2.0, 5.0, 72)]:
        m = simulate("BTCUSD", o_btc, h_btc, l_btc, c_btc, atr_btc, sig_btc, sl, tp, hold)
        print(
            f"BTC 72h Donchian [SL={sl}, TP={tp}, H={hold}]: N={m['total_trades']:3d} | WR={m['win_rate_pct']:4.1f}% | PF={m['profit_factor']:4.2f} | t={m['t_stat']:4.2f} | PnL={m['pnl_pct']:+5.1f}% | DD={m['max_drawdown_pct']:4.1f}%"
        )

    # 2. TEST CRUDE OIL (XTIUSD) US PIT BREAKOUT (13:00 - 16:00 UTC)
    print("\n--- Testing XTIUSD US Session Energy Momentum ---")
    r_xti = mt5.copy_rates_from_pos("XTIUSD", mt5.TIMEFRAME_H1, 0, 15000)
    df_xti = pd.DataFrame(r_xti)
    n_xti = len(df_xti)
    c_xti = df_xti["close"].values
    h_xti = df_xti["high"].values
    l_xti = df_xti["low"].values
    o_xti = df_xti["open"].values
    dts_xti = pd.DatetimeIndex(pd.to_datetime(df_xti["time"], unit="s", utc=True))
    hours_xti = dts_xti.hour
    atr_xti = calculate_atr(h_xti, l_xti, c_xti, 14)
    ema50_xti = calculate_ema(c_xti, 50)

    sig_xti = [None] * n_xti
    for i in range(50, n_xti):
        if hours_xti[i] in (13, 14):
            # Prior European session high/low (07:00 to 12:00 UTC, 6 bars)
            eu_h = np.max(h_xti[i - 6 : i])
            eu_l = np.min(l_xti[i - 6 : i])
            if c_xti[i] > eu_h and c_xti[i] > ema50_xti[i]:
                sig_xti[i] = "buy"
            elif c_xti[i] < eu_l and c_xti[i] < ema50_xti[i]:
                sig_xti[i] = "sell"

    for sl, tp, hold in [(1.0, 1.8, 12), (1.2, 2.0, 16), (1.5, 2.5, 20)]:
        m = simulate("XTIUSD", o_xti, h_xti, l_xti, c_xti, atr_xti, sig_xti, sl, tp, hold)
        print(
            f"XTI US Energy Breakout [SL={sl}, TP={tp}, H={hold}]: N={m['total_trades']:3d} | WR={m['win_rate_pct']:4.1f}% | PF={m['profit_factor']:4.2f} | t={m['t_stat']:4.2f} | PnL={m['pnl_pct']:+5.1f}% | DD={m['max_drawdown_pct']:4.1f}%"
        )

    # 3. TEST FOREX LIQUIDITY SWEEP (GBPUSD & AUDUSD)
    print("\n--- Testing GBPUSD & AUDUSD Liquidity Sweep Reversals ---")
    for fx_sym in ["GBPUSD", "AUDUSD", "USDJPY"]:
        r_fx = mt5.copy_rates_from_pos(fx_sym, mt5.TIMEFRAME_H1, 0, 15000)
        df_fx = pd.DataFrame(r_fx)
        n_fx = len(df_fx)
        c_fx = df_fx["close"].values
        h_fx = df_fx["high"].values
        l_fx = df_fx["low"].values
        o_fx = df_fx["open"].values
        dts_fx = pd.DatetimeIndex(pd.to_datetime(df_fx["time"], unit="s", utc=True))
        hours_fx = dts_fx.hour
        atr_fx = calculate_atr(h_fx, l_fx, c_fx, 14)

        sig_fx = [None] * n_fx
        for i in range(50, n_fx):
            if hours_fx[i] in (7, 8, 9):
                # Asian high/low (prior 7 bars)
                ah = np.max(h_fx[i - 7 : i])
                al = np.min(l_fx[i - 7 : i])
                # Sweep: bar went above Asian High, but closed back BELOW Asian High (Turtle Soup / Liquidity Grab)
                if h_fx[i] > ah and c_fx[i] < ah and c_fx[i] < o_fx[i]:
                    sig_fx[i] = "sell"
                elif l_fx[i] < al and c_fx[i] > al and c_fx[i] > o_fx[i]:
                    sig_fx[i] = "buy"

        for sl, tp, hold in [(0.8, 1.4, 8), (1.0, 1.6, 10), (1.2, 1.8, 12)]:
            m = simulate(fx_sym, o_fx, h_fx, l_fx, c_fx, atr_fx, sig_fx, sl, tp, hold)
            if m["total_trades"] >= 20:
                print(
                    f"{fx_sym} London Sweep Fade [SL={sl}, TP={tp}, H={hold}]: N={m['total_trades']:3d} | WR={m['win_rate_pct']:4.1f}% | PF={m['profit_factor']:4.2f} | t={m['t_stat']:4.2f} | PnL={m['pnl_pct']:+5.1f}% | DD={m['max_drawdown_pct']:4.1f}%"
                )

    mt5.shutdown()


if __name__ == "__main__":
    test_native()
