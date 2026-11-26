"""
IsolatedStrategyBacktestHarness: Institutional Isolated Strategy Backtesting & Walk-Forward Engine.

Provides strictly isolated, zero-lookahead historical bar-by-bar evaluation for any EdgeStrategy subclass.
Features:
1. Zero Lookahead Enforcement: Slices data temporally as of current bar timestamp.
2. Multi-Timeframe Alignment: Accurately feeds H1, M15, H4, and D1 candles using session.info["candle_cache"].
3. Simulation-to-Live Parity: Computes stops/targets matching EdgeStrategyRunner (ATR/ADR intraday levels when unspecified).
4. Realistic Friction Profile: Asset-specific spreads, volatility slippage, and commissions.
5. Institutional Statistical Gating: Integrates Walk-Forward Efficiency (WFE), Deflated Sharpe Ratio (DSR),
   Probabilistic Sharpe Ratio (PSR), and full AlphaValidation (2.0x cost stress, directional bias, split-half consistency).
"""

import asyncio
import logging
import math
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Type, Union

import re as _re
from types import SimpleNamespace
import numpy as np

from monika.application.analysis.strategies.base_strategy import CandleDict, EdgeSignal, EdgeStrategy
from monika.application.backtest.alpha_validation import AlphaValidation, validate_alpha
from monika.application.backtest.outcome_evaluator import ASSET_FRICTION_PROFILE
from monika.application.backtest.performance_metrics import (
    compute_trade_statistics,
    window_days_from_trades,
)
from monika.application.backtest.statistical_tests import (
    compute_sample_moments,
    deflated_sharpe_ratio,
    probabilistic_sharpe_ratio,
)
from monika.domain.market.instrument_identity import is_equity_cfd_symbol, symbol_query_aliases
from monika.domain.ports.backtest_port import BacktestTradeRecord as BacktestTrade, get_backtest_data_port
from monika.domain.risk.position_sizing import get_instrument_spec

from monika.application.backtest.isolated_harness_models import (
    _RE_EMA,
    _RE_FROM,
    _RE_GT,
    _RE_GTE,
    _RE_LT,
    _RE_LTE,
    _RE_RSI,
    _RE_SMA,
    _RE_SYM,
    _RE_SYM_IN,
    HarnessMetrics,
    MockIndicatorRow,
    MockStructureBreakRow,
    MockTimesFMForecastRow,
    StrategyTradeRecord,
    _PriceRow,
    _coerce_candle_dt,
    _get_parsed_from,
    _get_parsed_indicator,
    resample_candles,
)
from monika.application.backtest.isolated_harness_session import ZeroLookaheadSliceSession
from monika.application.backtest.isolated_harness_simulation import (
    _isolated_harness_simulation__resolve_sl_tp,
    _isolated_harness_simulation_run_simulation,
)
from monika.application.backtest.isolated_harness_walkforward import _isolated_harness_walkforward_run_walk_forward

logger = logging.getLogger("TradingAgent.IsolatedHarness")


from monika.application.backtest.isolated_harness_candle_sim import (
    _isolated_harness_candle_sim__run_simulation_on_candles,
    _isolated_harness_candle_sim_generate_markdown_report,
)


class IsolatedStrategyBacktestHarness:
    """
    Isolated Backtesting & Walk-Forward Optimization Harness for EdgeStrategy instances.
    Enforces deterministic clock freezing, multi-timeframe alignment, and conservative execution.
    """

    def __init__(
        self,
        strategy: Optional[Union[Type[EdgeStrategy], EdgeStrategy]] = None,
        symbol: str = "EURUSD",
        settings: Optional[Dict[str, Any]] = None,
        strategy_cls: Optional[Union[Type[EdgeStrategy], EdgeStrategy]] = None,
        strategy_params: Optional[Dict[str, Any]] = None,
        custom_friction_profile: Optional[Dict[str, Dict[str, float]]] = None,
        fail_fast_on_error: bool = False,
        parity_mode: bool = False,
        initial_equity: float = 10000.0,
    ):
        target_strat = strategy if strategy is not None else strategy_cls
        if target_strat is None:
            raise ValueError("Either strategy or strategy_cls must be provided.")
        self.settings = dict(settings or {})
        self.strategy_params = dict(strategy_params or {})
        self.symbol = symbol.upper()
        self.strategy_cls = target_strat if isinstance(target_strat, type) else target_strat.__class__
        self.strategy_instance = target_strat if not isinstance(target_strat, type) else None
        self.fail_fast_on_error = fail_fast_on_error
        self.parity_mode = bool(parity_mode)
        self.initial_equity = float(initial_equity)
        self.last_gap_report: Optional[tuple[int, float]] = None

        # Build friction profile
        friction_dict = dict(ASSET_FRICTION_PROFILE)
        if custom_friction_profile:
            friction_dict.update(custom_friction_profile)
        default_friction = (
            {"spread_pips": 2.0, "slippage_pips": 1.0}
            if is_equity_cfd_symbol(self.symbol)
            else {"spread_pips": 1.5, "slippage_pips": 0.5}
        )
        self.friction = friction_dict.get(self.symbol, default_friction)

        # Pip size determination via SSOT InstrumentSpec
        spec = get_instrument_spec(self.symbol)
        self.pip_size = float(getattr(spec, "pip_size", 0.0001) or 0.0001)

        self.spread_cost = self.friction.get("spread_pips", 1.5) * self.pip_size
        self.slippage_cost = self.friction.get("slippage_pips", 0.5) * self.pip_size

    def _get_strategy_instance(self) -> EdgeStrategy:
        if self.strategy_instance is not None:
            inst = self.strategy_instance
        else:
            try:
                inst = self.strategy_cls(self.settings)
            except TypeError:
                try:
                    inst = self.strategy_cls(**self.settings)
                except TypeError:
                    inst = self.strategy_cls()

        if self.strategy_params and hasattr(inst, "cfg"):
            inst.cfg = dict(getattr(inst, "cfg", {}))
            inst.cfg.update(self.strategy_params)
        return inst

    async def fetch_historical_candles(
        self,
        session: Any,
        timeframe: str = "H1",
        start_date: Optional[datetime] = None,
        end_date: Optional[datetime] = None,
        limit: int = 1500,
        symbol_override: Optional[str] = None,
    ) -> List[CandleDict]:
        """Fetch historical candles in strictly chronological order."""
        target_sym = (symbol_override or self.symbol).upper()
        aliases = symbol_query_aliases(target_sym)
        port = get_backtest_data_port(session)
        raw_rows = (
            await port.get_ohlcv_bars(
                aliases if len(aliases) > 1 else [target_sym],
                timeframe.upper(),
                start_date=start_date,
                end_date=end_date,
                limit=limit,
                ascending=False,
            )
            if port is not None
            else []
        )
        rows = [SimpleNamespace(**r) for r in raw_rows]
        if len(rows) > 1 and hasattr(rows[0], "timestamp") and hasattr(rows[-1], "timestamp"):
            if rows[0].timestamp and rows[-1].timestamp and rows[0].timestamp > rows[-1].timestamp:
                chronological_rows = list(reversed(rows))
            else:
                chronological_rows = list(rows)
        else:
            chronological_rows = list(rows)

        candles = [
            CandleDict(
                {
                    "timestamp": getattr(r, "timestamp", None),
                    "time": getattr(r, "timestamp", None),
                    "open": float(getattr(r, "open", 0.0)),
                    "high": float(getattr(r, "high", 0.0)),
                    "low": float(getattr(r, "low", 0.0)),
                    "close": float(getattr(r, "close", 0.0)),
                    "volume": float(getattr(r, "volume", 0.0) or 0.0),
                }
            )
            for r in chronological_rows
        ]
        if len(candles) >= 2:
            from monika.application.backtest.price_series import CanonicalPriceLoader

            ts_list = [dt for c in candles if (dt := _coerce_candle_dt(c)) is not None]
            if len(ts_list) >= 2:
                self.last_gap_report = CanonicalPriceLoader(self.settings).count_gaps(
                    ts_list, symbol=target_sym, timeframe=timeframe.upper()
                )
        return candles

    def _calculate_atr(self, candles: Sequence[CandleDict], period: int = 14) -> float:
        """Compute Wilder's ATR over a candle slice."""
        if len(candles) < period + 1:
            return float(candles[-1].close) * 0.005 if candles else 0.001
        sub = candles[-(period + 1) :]
        tr_list = []
        for j in range(1, len(sub)):
            c = sub[j]
            prev_c = sub[j - 1]
            tr = max(
                c.high - c.low,
                abs(c.high - prev_c.close),
                abs(c.low - prev_c.close),
            )
            tr_list.append(tr)
        return float(np.mean(tr_list)) if tr_list else float(candles[-1].close) * 0.005

    def _calculate_trade_pnl(
        self,
        direction: str,
        entry_price: float,
        exit_price: float,
        sl: float,
    ) -> tuple[float, float, float]:
        """
        Calculates risk-normalized return (R-multiple) and standardized equity return.
        1R = initial distance to stop loss.
        Standard return normalized to 1.0% equity risk per trade.
        Returns: (equity_return, pnl_pct, r_multiple)
        """
        price_diff = (exit_price - entry_price) if direction == "buy" else (entry_price - exit_price)
        risk_dist = abs(entry_price - sl)
        if risk_dist > 1e-7:
            r_multiple = price_diff / risk_dist
        else:
            r_multiple = (price_diff / entry_price) * 100.0 if entry_price > 0 else 0.0

        equity_return = r_multiple * 0.01
        pnl_pct = r_multiple * 1.0
        return round(equity_return, 5), round(pnl_pct, 3), round(r_multiple, 3)

    async def run_single_window(self, *args: Any, **kwargs: Any) -> Any:
        return await self.run_simulation(*args, **kwargs)

    def _compute_metrics(self, returns: List[float], records: List[StrategyTradeRecord]) -> HarnessMetrics:
        """Calculates comprehensive institutional performance metrics."""
        if not returns:
            return HarnessMetrics(0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0)

        total_trades = len(returns)
        wins = [r for r in returns if r > 0.0]
        losses = [r for r in returns if r < 0.0]

        win_rate_pct = round((len(wins) / total_trades) * 100.0, 1)

        sum_wins = sum(wins)
        sum_losses = abs(sum(losses))
        profit_factor = round(sum_wins / sum_losses, 2) if sum_losses > 1e-9 else (10.0 if sum_wins > 0 else 0.0)

        mean_ret = float(np.mean(returns))
        std_ret = float(np.std(returns, ddof=1)) if len(returns) > 1 else 1e-6

        # Canonical statistics: a per-trade ratio, an annualised ratio derived
        # from the observed trade frequency, and the t-statistic kept separate.
        stats = compute_trade_statistics(returns, window_days=window_days_from_trades(records))
        sharpe_ratio = stats["annualized_sharpe"] if stats["annualized_sharpe"] is not None else 0.0

        downside_var = sum(r * r for r in losses) / max(1, total_trades) if losses else 0.0
        downside_std = math.sqrt(downside_var) if downside_var > 0 else 1e-6
        sortino_ratio = (
            round(float((mean_ret / (downside_std + 1e-9)) * stats["trades_per_year"] ** 0.5), 2)
            if stats["trades_per_year"]
            else 0.0
        )

        # Fast-path via native Rust equity & drawdown evaluator
        from monika.core.native.rust_bridge import sim_equity_and_drawdown_f64

        native_res = sim_equity_and_drawdown_f64(np.asarray(returns, dtype=np.float64)) if returns else None
        if native_res is not None:
            eq_arr, _, max_dd = native_res
            equity = float(eq_arr[-1]) if len(eq_arr) > 0 else 1.0
        else:
            equity = 1.0
            peak = 1.0
            max_dd = 0.0
            for r in returns:
                equity *= 1.0 + r
                if equity > peak:
                    peak = equity
                dd = ((peak - equity) / peak) * 100.0 if peak > 0 else 0.0
                if dd > max_dd:
                    max_dd = dd

        total_pnl_pct = round((equity - 1.0) * 100.0, 2)
        calmar_ratio = round(total_pnl_pct / max_dd, 2) if max_dd > 0.01 else (10.0 if total_pnl_pct > 0 else 0.0)

        return HarnessMetrics(
            total_trades=total_trades,
            win_rate_pct=win_rate_pct,
            profit_factor=profit_factor,
            sharpe_ratio=sharpe_ratio,
            sortino_ratio=sortino_ratio,
            max_drawdown_pct=round(max_dd, 2),
            total_pnl_pct=total_pnl_pct,
            calmar_ratio=calmar_ratio,
            trade_returns=returns,
            trades=records,
            per_trade_sharpe=round(float(stats["per_trade_sharpe"]), 3),
            t_statistic=float(stats["t_statistic"]),
            trades_per_year=stats["trades_per_year"],
            window_days=stats["window_days"],
            is_reliable=bool(stats["is_reliable"]),
        )

    def _resolve_sl_tp(self, *args: Any, **kwargs: Any) -> Any:
        return _isolated_harness_simulation__resolve_sl_tp(self, *args, **kwargs)

    async def run_simulation(self, *args: Any, **kwargs: Any) -> Any:
        return await _isolated_harness_simulation_run_simulation(self, *args, **kwargs)

    async def run_walk_forward(self, *args: Any, **kwargs: Any) -> Any:
        return await _isolated_harness_walkforward_run_walk_forward(self, *args, **kwargs)

    async def _run_simulation_on_candles(self, *args: Any, **kwargs: Any) -> Any:
        return await _isolated_harness_candle_sim__run_simulation_on_candles(self, *args, **kwargs)

    def generate_markdown_report(self, *args: Any, **kwargs: Any) -> Any:
        return _isolated_harness_candle_sim_generate_markdown_report(self, *args, **kwargs)
