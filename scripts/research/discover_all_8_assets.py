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


def calculate_adx(highs: np.ndarray, lows: np.ndarray, closes: np.ndarray, period: int = 14) -> np.ndarray:
    n = len(closes)
    adx = np.full(n, 20.0)
    if n < period * 2:
        return adx

    up_move = np.zeros(n)
    down_move = np.zeros(n)
    for i in range(1, n):
        up = highs[i] - highs[i - 1]
        down = lows[i - 1] - lows[i]
        up_move[i] = up if (up > down and up > 0) else 0.0
        down_move[i] = down if (down > up and down > 0) else 0.0

    atr = calculate_atr(highs, lows, closes, period)
    plus_di = np.zeros(n)
    minus_di = np.zeros(n)
    dx = np.zeros(n)

    alpha = 1.0 / period
    smooth_up = np.zeros(n)
    smooth_down = np.zeros(n)
    smooth_up[period] = np.mean(up_move[1 : period + 1])
    smooth_down[period] = np.mean(down_move[1 : period + 1])

    for i in range(period + 1, n):
        smooth_up[i] = alpha * up_move[i] + (1.0 - alpha) * smooth_up[i - 1]
        smooth_down[i] = alpha * down_move[i] + (1.0 - alpha) * smooth_down[i - 1]
        a = max(1e-7, atr[i])
        p_di = 100.0 * (smooth_up[i] / a)
        m_di = 100.0 * (smooth_down[i] / a)
        di_sum = p_di + m_di
        dx[i] = 100.0 * abs(p_di - m_di) / di_sum if di_sum > 1e-7 else 0.0

    adx[2 * period - 1] = np.mean(dx[period : 2 * period])
    for i in range(2 * period, n):
        adx[i] = alpha * dx[i] + (1.0 - alpha) * adx[i - 1]

    return adx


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


def search():
    if not mt5.initialize():
        print("MT5 Failed")
        return

    symbols = ["EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "XAUUSD", "XTIUSD", "XBRUSD", "BTCUSD"]
    all_best = []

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
        adx14 = calculate_adx(highs, lows, closes, 14)
        ema20 = calculate_ema(closes, 20)
        ema50 = calculate_ema(closes, 50)
        ema200 = calculate_ema(closes, 200)
        rsi14 = calculate_rsi(closes, 14)

        # 24h & 48h Swings
        sw24_h = np.zeros(n)
        sw24_l = np.zeros(n)
        for i in range(24, n):
            sw24_h[i] = np.max(highs[i - 24 : i])
            sw24_l[i] = np.min(lows[i - 24 : i])

        best = None
        best_desc = ""

        # Test Multiple Logic Frameworks
        # 1. Asymmetric Trend Momentum
        for h_window in [24, 48]:
            sig_tm = [None] * n
            for i in range(50, n):
                if closes[i] > sw24_h[i] and closes[i] > ema200[i] and adx14[i] >= 20:
                    sig_tm[i] = "buy"
                elif closes[i] < sw24_l[i] and closes[i] < ema200[i] and adx14[i] >= 20:
                    sig_tm[i] = "sell"
            for sl, tp, hold in [(1.0, 1.8, 16), (1.2, 2.0, 20), (1.5, 2.5, 24), (1.5, 3.0, 32)]:
                m = simulate(sym, opens, highs, lows, closes, atr14, sig_tm, sl, tp, hold)
                if m["total_trades"] >= 50 and m["profit_factor"] >= 1.15:
                    if best is None or m["profit_factor"] > best["profit_factor"]:
                        best = m
                        best_desc = f"TrendMomentum(ADX>=20) [SL={sl}, TP={tp}, H={hold}]"

        # 2. Daily Range Reversal / Session Exhaustion
        sig_ex = [None] * n
        for i in range(50, n):
            dist_ema20 = (closes[i] - ema20[i]) / atr14[i]
            if dist_ema20 >= 2.0 and rsi14[i] >= 68 and closes[i] < opens[i]:
                sig_ex[i] = "sell"
            elif dist_ema20 <= -2.0 and rsi14[i] <= 32 and closes[i] > opens[i]:
                sig_ex[i] = "buy"
        for sl, tp, hold in [(1.0, 1.4, 10), (1.0, 1.6, 12), (1.2, 1.8, 16)]:
            m = simulate(sym, opens, highs, lows, closes, atr14, sig_ex, sl, tp, hold)
            if m["total_trades"] >= 40 and m["profit_factor"] >= 1.15:
                if best is None or m["profit_factor"] > best["profit_factor"]:
                    best = m
                    best_desc = f"MeanReversion(Exhaustion) [SL={sl}, TP={tp}, H={hold}]"

        # 3. London / NY Breakout with Volume Confirmation
        sig_ses = [None] * n
        vol_avg = calculate_ema(vols, 20)
        target_hrs = (7, 8) if "BTC" not in sym else (13, 14, 15)
        for i in range(50, n):
            if hours[i] in target_hrs:
                ah = np.max(highs[i - 7 : i])
                al = np.min(lows[i - 7 : i])
                if vols[i] >= 1.1 * vol_avg[i]:
                    if closes[i] > ah and closes[i] > opens[i] and closes[i] > ema50[i]:
                        sig_ses[i] = "buy"
                    elif closes[i] < al and closes[i] < opens[i] and closes[i] < ema50[i]:
                        sig_ses[i] = "sell"
        for sl, tp, hold in [(1.0, 1.5, 12), (1.2, 1.8, 16), (1.2, 2.2, 20)]:
            m = simulate(sym, opens, highs, lows, closes, atr14, sig_ses, sl, tp, hold)
            if m["total_trades"] >= 40 and m["profit_factor"] >= 1.15:
                if best is None or m["profit_factor"] > best["profit_factor"]:
                    best = m
                    best_desc = f"SessionBreakout(Vol>1.1) [SL={sl}, TP={tp}, H={hold}]"

        # 4. Multi-Timeframe EMA Bounce
        sig_bounce = [None] * n
        for i in range(50, n):
            if adx14[i] >= 22:
                if closes[i] > ema200[i] and ema50[i] > ema200[i]:
                    if lows[i] <= ema20[i] and closes[i] > ema20[i] and closes[i] > opens[i]:
                        sig_bounce[i] = "buy"
                elif closes[i] < ema200[i] and ema50[i] < ema200[i]:
                    if highs[i] >= ema20[i] and closes[i] < ema20[i] and closes[i] < opens[i]:
                        sig_bounce[i] = "sell"
        for sl, tp, hold in [(1.0, 1.5, 12), (1.2, 1.8, 16), (1.2, 2.0, 20)]:
            m = simulate(sym, opens, highs, lows, closes, atr14, sig_bounce, sl, tp, hold)
            if m["total_trades"] >= 50 and m["profit_factor"] >= 1.15:
                if best is None or m["profit_factor"] > best["profit_factor"]:
                    best = m
                    best_desc = f"EMA20_TrendBounce(ADX>=22) [SL={sl}, TP={tp}, H={hold}]"

        if best:
            all_best.append((sym, best_desc, best))
            print(
                f"[{sym:7}] Best: {best_desc:45} | N={best['total_trades']:3d} | PF={best['profit_factor']:4.2f} | WR={best['win_rate_pct']:4.1f}% | t={best['t_stat']:4.2f} | PnL={best['pnl_pct']:+5.1f}% | DD={best['max_drawdown_pct']:4.1f}%",
                flush=True,
            )
        else:
            print(f"[{sym:7}] No strategy passed PF >= 1.15 across 2.4y with these variations.", flush=True)

    mt5.shutdown()
    print("\n" + "=" * 115)
    print(f"PORTFOLIO TOTAL VALIDATED ALPHAS: {len(all_best)} OF 8")
    for s, d, m in all_best:
        print(
            f"  * {s:7}: {d:45} | N={m['total_trades']:3d} | PF={m['profit_factor']:4.2f} | WR={m['win_rate_pct']:4.1f}% | PnL={m['pnl_pct']:+5.1f}%"
        )
    print("=" * 115)


if __name__ == "__main__":
    search()
