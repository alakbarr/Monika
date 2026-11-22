import asyncio
import os
import sys

BASE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SRC_DIR = os.path.join(BASE_DIR, "src")
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

from monika.infrastructure.database.db import get_session
from monika.application.analysis.strategies.london_trend_breakout import LondonTrendBreakoutStrategy
from monika.application.analysis.strategies.london_gold_breakout import LondonGoldBreakoutStrategy
from monika.application.analysis.strategies.crude_london_breakout import CrudeLondonBreakoutStrategy
from monika.application.analysis.strategies.btc_us_momentum import BTCUSMomentumStrategy
from monika.application.analysis.strategies.vwap_reversion import VWAPMeanReversionStrategy
from monika.application.backtest.isolated_strategy_harness import IsolatedStrategyBacktestHarness

STRATS = [
    (LondonTrendBreakoutStrategy, ["GBPUSD", "AUDUSD"]),
    (LondonGoldBreakoutStrategy, ["XAUUSD"]),
    (CrudeLondonBreakoutStrategy, ["XTIUSD", "XBRUSD"]),
    (BTCUSMomentumStrategy, ["BTCUSD"]),
    (VWAPMeanReversionStrategy, ["EURUSD", "USDJPY"]),
]

PARAM_GRID = [
    {"sl_mult": 1.0, "tp_mult": 1.4, "max_hold_hours": 12},
    {"sl_mult": 1.0, "tp_mult": 1.6, "max_hold_hours": 16},
    {"sl_mult": 1.2, "tp_mult": 1.6, "max_hold_hours": 16},
    {"sl_mult": 1.2, "tp_mult": 1.8, "max_hold_hours": 20},
    {"sl_mult": 1.2, "tp_mult": 2.0, "max_hold_hours": 24},
    {"sl_mult": 1.4, "tp_mult": 2.0, "max_hold_hours": 24},
    {"sl_mult": 1.5, "tp_mult": 2.2, "max_hold_hours": 28},
    {"sl_mult": 1.5, "tp_mult": 2.5, "max_hold_hours": 32},
]


async def run_calibration():
    print("=" * 110)
    print("CALIBRATING MONIKA STRATEGIES ACROSS 2.4 YEARS (15,000 H1 BARS)")
    print("=" * 110)

    async with get_session() as session:
        for strat_cls, symbols in STRATS:
            strat_name = strat_cls.strategy_id
            print(f"\n>>> Strategy: {strat_name} (Applicable: {symbols})")
            for sym in symbols:
                best_m = None
                best_p = None
                for p in PARAM_GRID:
                    settings = {
                        "sl_mult": p["sl_mult"],
                        "tp_mult": p["tp_mult"],
                        "max_hold_hours": p["max_hold_hours"],
                    }
                    h = IsolatedStrategyBacktestHarness(strat_cls, sym, settings=settings)
                    m = await h.run_simulation(session, lookback_candles=15000, max_hold_bars=p["max_hold_hours"])
                    if m.total_trades >= 30 and m.profit_factor >= 1.20 and m.t_statistic >= 1.5:
                        if best_m is None or m.total_pnl_pct > best_m.total_pnl_pct:
                            best_m = m
                            best_p = p

                if best_m is not None:
                    print(
                        f"  [PASSED] {sym:7}: PnL=+{best_m.total_pnl_pct:5.1f}% | PF={best_m.profit_factor:4.2f} | "
                        f"WR={best_m.win_rate_pct:4.1f}% | t={best_m.t_statistic:4.2f} | DD={best_m.max_drawdown_pct:4.1f}% | "
                        f"N={best_m.total_trades:3d} | Params={best_p}"
                    )
                else:
                    # Print baseline with default param to diagnose
                    h_base = IsolatedStrategyBacktestHarness(strat_cls, sym)
                    m_base = await h_base.run_simulation(session, lookback_candles=15000)
                    print(
                        f"  [UNFILTERED BASELINE] {sym:7}: PnL={m_base.total_pnl_pct:5.1f}% | PF={m_base.profit_factor:4.2f} | "
                        f"WR={m_base.win_rate_pct:4.1f}% | t={m_base.t_statistic:4.2f} | DD={m_base.max_drawdown_pct:4.1f}% | "
                        f"N={m_base.total_trades:3d}"
                    )


if __name__ == "__main__":
    asyncio.run(run_calibration())
