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


def simulate_trades(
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
    spread_pips: float,
    slippage_pips: float,
) -> dict[str, Any]:
    n = len(closes)
    pip_size = get_pip_size(symbol)
    spread_cost = spread_pips * pip_size
    slippage_cost = slippage_pips * pip_size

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
        risk = abs(entry - sl)
        r_mult = diff / risk if risk > 1e-7 else 0.0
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


def test_regime_filtering():
    if not mt5.initialize():
        print("MT5 Failed")
        return

    symbols = ["EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "XAUUSD", "XTIUSD", "XBRUSD", "BTCUSD"]

    print("=" * 110)
    print("TESTING REGIME-CONDITIONED STRATEGIES ACROSS 2.4 YEARS (15,000 H1 BARS)")
    print("=" * 110)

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
        h4_ema50 = calculate_ema(closes, 50 * 4)
        h4_ema200 = calculate_ema(closes, 200 * 4)
        vol_ma20 = calculate_ema(vols, 20)

        f_info = ASSET_FRICTION_PROFILE.get(sym, {"spread_pips": 1.5, "slippage_pips": 0.5})
        spread = f_info.get("spread_pips", 1.5)
        slip = f_info.get("slippage_pips", 0.5)

        # 1. Regime-Conditioned London/Session Breakout (Requires ADX >= 20 and H4 Trend Alignment)
        sigs_breakout = [None] * n
        for i in range(50, n):
            target_hours = (
                (7, 8) if sym in ("GBPUSD", "EURUSD", "AUDUSD", "XAUUSD", "XTIUSD", "XBRUSD") else (13, 14, 15)
            )
            if hours[i] in target_hours:
                # Asian high/low (prior 7 bars)
                ah = np.max(highs[i - 7 : i])
                al = np.min(lows[i - 7 : i])
                # REGIME FILTER: ADX >= 20 (active trending environment) and H4 trend alignment
                is_trending = adx14[i] >= 20.0
                h4_bull = closes[i] > h4_ema50[i] and h4_ema50[i] > h4_ema200[i]
                h4_bear = closes[i] < h4_ema50[i] and h4_ema50[i] < h4_ema200[i]
                vol_expansion = vols[i] >= 1.1 * vol_ma20[i]

                if is_trending and h4_bull and closes[i] > ah and closes[i] > opens[i] and vol_expansion:
                    sigs_breakout[i] = "buy"
                elif is_trending and h4_bear and closes[i] < al and closes[i] < opens[i] and vol_expansion:
                    sigs_breakout[i] = "sell"

        m_break = simulate_trades(sym, opens, highs, lows, closes, atr14, sigs_breakout, 1.2, 2.2, 24, spread, slip)

        # 2. Regime-Conditioned Mean Reversion (Requires ADX < 20 or Range-bound, Price stretched)
        sigs_reversion = [None] * n
        for i in range(50, n):
            is_ranging = adx14[i] < 22.0
            dist_ema50 = (closes[i] - ema50[i]) / atr14[i]
            if is_ranging and dist_ema50 <= -2.0 and closes[i] > opens[i]:
                sigs_reversion[i] = "buy"
            elif is_ranging and dist_ema50 >= 2.0 and closes[i] < opens[i]:
                sigs_reversion[i] = "sell"

        m_rev = simulate_trades(sym, opens, highs, lows, closes, atr14, sigs_reversion, 1.0, 1.8, 16, spread, slip)

        # 3. Multi-Timeframe Trend Continuation Pullback (H4 Trend + H1 EMA 50 Bounce with ADX >= 25)
        sigs_pullback = [None] * n
        for i in range(50, n):
            strong_trend = adx14[i] >= 22.0
            h4_bull = closes[i] > h4_ema50[i] and h4_ema50[i] > h4_ema200[i]
            h4_bear = closes[i] < h4_ema50[i] and h4_ema50[i] < h4_ema200[i]
            if strong_trend and h4_bull:
                if lows[i] <= ema50[i] and closes[i] > ema50[i] and closes[i] > opens[i]:
                    sigs_pullback[i] = "buy"
            elif strong_trend and h4_bear:
                if highs[i] >= ema50[i] and closes[i] < ema50[i] and closes[i] < opens[i]:
                    sigs_pullback[i] = "sell"

        m_pull = simulate_trades(sym, opens, highs, lows, closes, atr14, sigs_pullback, 1.2, 2.0, 24, spread, slip)

        print(f"\n[{sym:7}] Across 15,000 H1 Bars (2.4 Years):")
        print(
            f"  1. Trend Breakout (ADX>=20 + H4 Trend) : N={m_break['total_trades']:3d} | WR={m_break['win_rate_pct']:4.1f}% | PF={m_break['profit_factor']:4.2f} | t={m_break['t_stat']:4.2f} | DD={m_break['max_drawdown_pct']:4.1f}% | PnL={m_break['pnl_pct']:+5.1f}%"
        )
        print(
            f"  2. Range Reversion (ADX<22 + 2.0 ATR)  : N={m_rev['total_trades']:3d} | WR={m_rev['win_rate_pct']:4.1f}% | PF={m_rev['profit_factor']:4.2f} | t={m_rev['t_stat']:4.2f} | DD={m_rev['max_drawdown_pct']:4.1f}% | PnL={m_rev['pnl_pct']:+5.1f}%"
        )
        print(
            f"  3. MTF Trend Pullback (H4+H1 ADX>=22)  : N={m_pull['total_trades']:3d} | WR={m_pull['win_rate_pct']:4.1f}% | PF={m_pull['profit_factor']:4.2f} | t={m_pull['t_stat']:4.2f} | DD={m_pull['max_drawdown_pct']:4.1f}% | PnL={m_pull['pnl_pct']:+5.1f}%"
        )

    mt5.shutdown()


if __name__ == "__main__":
    test_regime_filtering()
