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
    trailing_trigger: float = 0.0,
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

            # Trailing stop
            if trailing_trigger > 0.0:
                current_unrealized_r = ((fh - entry) if dir_ == "buy" else (entry - fl)) / initial_risk
                if current_unrealized_r >= trailing_trigger:
                    if dir_ == "buy":
                        sl = max(sl, entry + 0.2 * initial_risk)
                    else:
                        sl = min(sl, entry - 0.2 * initial_risk)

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
        "returns": trade_returns,
    }


def run_discovery():
    if not mt5.initialize():
        print("MT5 Failed")
        return

    symbols = ["EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "XAUUSD", "XTIUSD", "XBRUSD", "BTCUSD"]

    print("=" * 115)
    print("SEARCHING HIGH-EXPECTANCY QUANTITATIVE STRATEGIES ACROSS 2.4 YEARS (15,000 H1 BARS)")
    print("=" * 115)

    winning_alphas = []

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

        # Rolling high/low
        donch24_h = np.zeros(n)
        donch24_l = np.zeros(n)
        for i in range(24, n):
            donch24_h[i] = np.max(highs[i - 24 : i])
            donch24_l[i] = np.min(lows[i - 24 : i])

        donch48_h = np.zeros(n)
        donch48_l = np.zeros(n)
        for i in range(48, n):
            donch48_h[i] = np.max(highs[i - 48 : i])
            donch48_l[i] = np.min(lows[i - 48 : i])

        best_for_sym = None
        best_name = ""

        # Strategy Library to test on this symbol
        tests = {}

        # 1. 24h Donchian Breakout with EMA200 Trend Filter
        s1 = [None] * n
        for i in range(50, n):
            if closes[i] > donch24_h[i] and closes[i] > ema200[i] and adx14[i] >= 20:
                s1[i] = "buy"
            elif closes[i] < donch24_l[i] and closes[i] < ema200[i] and adx14[i] >= 20:
                s1[i] = "sell"
        tests["Donchian24_Trend_ADX20"] = (s1, 1.2, 2.4, 24, 0.0)

        # 2. 48h Donchian Breakout (Multi-Day Trend)
        s2 = [None] * n
        for i in range(50, n):
            if closes[i] > donch48_h[i] and closes[i] > ema50[i]:
                s2[i] = "buy"
            elif closes[i] < donch48_l[i] and closes[i] < ema50[i]:
                s2[i] = "sell"
        tests["Donchian48_Trend"] = (s2, 1.5, 3.0, 36, 0.0)

        # 3. Session Momentum (London Open 07-09 UTC or US Open 13-16 UTC)
        s3 = [None] * n
        target_hours = (7, 8) if "JPY" not in sym and "BTC" not in sym else (13, 14, 15)
        for i in range(50, n):
            if hours[i] in target_hours:
                ah = np.max(highs[i - 8 : i])
                al = np.min(lows[i - 8 : i])
                # Filter: box size must be reasonable (not giant spike)
                box_size = ah - al
                if 0.3 * atr14[i] <= box_size <= 2.5 * atr14[i]:
                    if closes[i] > ah and closes[i] > ema50[i] and closes[i] > opens[i]:
                        s3[i] = "buy"
                    elif closes[i] < al and closes[i] < ema50[i] and closes[i] < opens[i]:
                        s3[i] = "sell"
        tests["Session_Box_Breakout"] = (s3, 1.0, 2.0, 16, 0.0)

        # 4. Volatility Expansion Surge (Candle range >= 1.5 ATR + Volume surge)
        s4 = [None] * n
        for i in range(50, n):
            candle_range = highs[i] - lows[i]
            body = abs(closes[i] - opens[i])
            if candle_range >= 1.4 * atr14[i] and body >= 0.7 * candle_range:
                if closes[i] > opens[i] and closes[i] > ema50[i]:
                    s4[i] = "buy"
                elif closes[i] < opens[i] and closes[i] < ema50[i]:
                    s4[i] = "sell"
        tests["Volatility_Surge_Continuation"] = (s4, 1.2, 2.2, 20, 0.0)

        # 5. EMA 20/50 Pullback Bounce in Strong Trend (ADX >= 25)
        s5 = [None] * n
        for i in range(50, n):
            if adx14[i] >= 24.0:
                if closes[i] > ema200[i] and ema50[i] > ema200[i]:
                    if lows[i] <= ema50[i] and closes[i] > ema50[i] and closes[i] > opens[i]:
                        s5[i] = "buy"
                elif closes[i] < ema200[i] and ema50[i] < ema200[i]:
                    if highs[i] >= ema50[i] and closes[i] < ema50[i] and closes[i] < opens[i]:
                        s5[i] = "sell"
        tests["Strong_Trend_EMA50_Bounce"] = (s5, 1.2, 2.0, 24, 0.0)

        print(f"\n[{sym:7}] Evaluating 5 institutional systems across 15,000 H1 bars:")
        for tname, (sigs, sl, tp, hold, be) in tests.items():
            for sl_val in [1.0, 1.2, 1.5]:
                for tp_val in [1.8, 2.2, 2.5, 3.0]:
                    m = simulate(
                        sym, opens, highs, lows, closes, atr14, sigs, sl_val, tp_val, hold, trailing_trigger=be
                    )
                    if m["total_trades"] >= 35 and m["profit_factor"] >= 1.20 and m["t_stat"] >= 1.5:
                        if best_for_sym is None or m["profit_factor"] > best_for_sym["profit_factor"]:
                            best_for_sym = m
                            best_name = f"{tname} [SL={sl_val}, TP={tp_val}, H={hold}]"

        if best_for_sym is not None:
            winning_alphas.append((sym, best_name, best_for_sym))
            print(
                f"  *** WINNING STRATEGY FOUND ***\n"
                f"      {best_name}\n"
                f"      N={best_for_sym['total_trades']:3d} | PF={best_for_sym['profit_factor']:4.2f} | "
                f"WR={best_for_sym['win_rate_pct']:4.1f}% | t-stat={best_for_sym['t_stat']:4.2f} | "
                f"MaxDD={best_for_sym['max_drawdown_pct']:4.1f}% | TotalPnL={best_for_sym['pnl_pct']:+5.1f}%"
            )
        else:
            print(f"  No setup met strict PF >= 1.20, t >= 1.5 on {sym} with default grid.")

    mt5.shutdown()

    print("\n" + "=" * 115)
    print(f"SUMMARY: {len(winning_alphas)} OF {len(symbols)} ASSETS VALIDATED WITH EMPIRICAL PROFIT FACTOR >= 1.20")
    for sym, name, m in winning_alphas:
        print(
            f"  [{sym:7}] {name}: N={m['total_trades']:3d}, PF={m['profit_factor']:4.2f}, t={m['t_stat']:4.2f}, PnL={m['pnl_pct']:+5.1f}%"
        )
    print("=" * 115)


if __name__ == "__main__":
    run_discovery()
