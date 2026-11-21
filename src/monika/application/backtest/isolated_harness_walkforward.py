import asyncio
import logging
import math
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Type, Union

if TYPE_CHECKING:
    from monika.application.backtest.isolated_strategy_harness import IsolatedStrategyBacktestHarness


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
    HarnessMetrics,
    StrategyTradeRecord,
    _coerce_candle_dt,
)

logger = logging.getLogger("TradingAgent.IsolatedHarness")


async def _isolated_harness_walkforward_run_walk_forward(
    self: "IsolatedStrategyBacktestHarness",
    session: Any,
    n_folds: int = 4,
    is_ratio: float = 0.65,
    total_candles: int = 1500,
    min_candles: int = 120,
    trial_counter: int = 1,
    param_specs: Optional[List[Any]] = None,
) -> Dict[str, Any]:
    """
    Executes rolling-window Walk-Forward Optimization (WFO).
    Applies Deflated Sharpe Ratio (DSR) and AlphaValidation across stitched OOS trades.
    Ensures zero-lookahead, full dataset coverage, and optional fold-level plateau optimization.
    """
    strat_instance = self._get_strategy_instance()
    primary_tf = str(
        getattr(strat_instance, "execution_timeframe", None) or getattr(strat_instance, "entry_timeframe", "H1") or "H1"
    ).upper()
    all_candles = await self.fetch_historical_candles(session=session, timeframe=primary_tf, limit=total_candles)
    if not all_candles and primary_tf != "H1":
        all_candles = await self.fetch_historical_candles(session=session, timeframe="H1", limit=total_candles)

    if len(all_candles) < min_candles:
        return {
            "passed": False,
            "overall_wfe": 0.0,
            "aggregate_is_sharpe": 0.0,
            "aggregate_oos_sharpe": 0.0,
            "dsr": 0.0,
            "total_oos_trades": 0,
            "reason": f"Insufficient candles ({len(all_candles)} < {min_candles})",
        }

    N = len(all_candles)
    total_oos = int(N * (1.0 - is_ratio))
    oos_size = max(10, total_oos // n_folds)
    is_size = int(N * is_ratio)

    is_sharpes: List[float] = []
    oos_sharpes: List[float] = []
    is_pnls: List[float] = []
    oos_pnls: List[float] = []
    all_oos_trades: List[StrategyTradeRecord] = []

    for fold_idx in range(n_folds):
        oos_start = N - (n_folds - fold_idx) * oos_size
        oos_end = oos_start + oos_size
        is_start = max(0, oos_start - is_size)
        is_end = oos_start

        is_candles = all_candles[is_start:is_end]
        oos_candles = all_candles[oos_start:oos_end]

        if len(is_candles) < 20 or len(oos_candles) < 5:
            continue

        # In-Sample Plateau Optimization per fold if param_specs supplied (Anti-Leakage)
        if param_specs and len(is_candles) >= 30:
            try:
                from monika.application.analysis.calculators.quant_plateau_optimizer import QuantPlateauOptimizer

                async def _eval_fold_plateau(params: Dict[str, Any]) -> Dict[str, Any]:
                    self.strategy_params = params
                    m = await self._run_simulation_on_candles(is_candles)
                    return {
                        "sharpe": m.sharpe_ratio,
                        "trades": m.total_trades,
                        "trade_returns": [t.pnl_pct / 100.0 for t in m.trades],
                        "pnl_pct": m.total_pnl_pct,
                    }

                fold_opt = QuantPlateauOptimizer(
                    param_space=param_specs,
                    n_trials=8,
                    n_neighbors_per_candidate=2,
                    min_trade_count=3,
                )
                fold_opt_res = await fold_opt.optimize(_eval_fold_plateau)
                if (
                    fold_opt_res
                    and getattr(fold_opt_res, "found_plateau", getattr(fold_opt_res, "best_plateau_score", 0.0) > 0.0)
                    and fold_opt_res.best_parameters
                ):
                    self.strategy_params = fold_opt_res.best_parameters
            except Exception as fold_err:
                logger.debug(f"[IsolatedHarness] Fold {fold_idx} plateau opt note: {fold_err}")

        is_metrics = await self._run_simulation_on_candles(is_candles)
        oos_metrics = await self._run_simulation_on_candles(oos_candles)

        is_sharpes.append(is_metrics.sharpe_ratio)
        oos_sharpes.append(oos_metrics.sharpe_ratio)
        is_pnls.append(is_metrics.total_pnl_pct)
        oos_pnls.append(oos_metrics.total_pnl_pct)
        all_oos_trades.extend(oos_metrics.trades)

    avg_is_sharpe = float(np.mean(is_sharpes)) if is_sharpes else 0.0
    avg_oos_sharpe = float(np.mean(oos_sharpes)) if oos_sharpes else 0.0

    # Institutional Annualized WFE (Robert Pardo): OOS Sharpe / IS Sharpe
    if avg_is_sharpe > 0.1:
        wfe = round(max(0.0, avg_oos_sharpe) / avg_is_sharpe, 2)
    else:
        wfe = 0.0

    # Deflated Sharpe Ratio (DSR) using actual observed OOS trades with consistent trade-level scale
    oos_returns = [t.pnl_pct / 100.0 for t in all_oos_trades]
    _, _, oos_skew, oos_kurt = compute_sample_moments(oos_returns) if len(oos_returns) >= 3 else (0.0, 0.0, 0.0, 0.0)

    if len(oos_returns) >= 3 and np.std(oos_returns, ddof=1) > 1e-9:
        trade_sr = float(np.mean(oos_returns) / np.std(oos_returns, ddof=1))
        dsr_score = deflated_sharpe_ratio(
            observed_sr=trade_sr,
            n_trials=max(1, trial_counter),
            n_obs=len(all_oos_trades),
            skew=oos_skew,
            excess_kurt=oos_kurt,
            sr_std=max(0.1, 1.0 / math.sqrt(len(all_oos_trades))),
        )
    else:
        dsr_score = 0.5 if avg_oos_sharpe > 0 else 0.0

    eq_exempt = (
        True
        if (
            getattr(self.strategy_cls, "factor_family", "") == "mean_reversion_equity"
            or getattr(self.strategy_cls, "strategy_id", "") == "connors_rsi2_equity"
        )
        else None
    )
    alpha_val = validate_alpha(
        trades=all_oos_trades,
        cost_multiplier=2.0,
        directional_bias_exempt=eq_exempt,
    )

    passed = bool(
        wfe >= 0.60
        and avg_oos_sharpe >= 0.50
        and len(all_oos_trades) >= 5
        and (dsr_score >= 0.90 if len(all_oos_trades) >= 15 else True)
        and alpha_val.passed
    )

    return {
        "passed": passed,
        "overall_wfe": wfe,
        "aggregate_is_sharpe": round(avg_is_sharpe, 2),
        "aggregate_oos_sharpe": round(avg_oos_sharpe, 2),
        "dsr": round(dsr_score, 2),
        "total_oos_trades": len(all_oos_trades),
        "alpha_validation": alpha_val,
        "all_oos_trades": all_oos_trades,
        "is_sharpes": is_sharpes,
        "oos_sharpes": oos_sharpes,
    }
