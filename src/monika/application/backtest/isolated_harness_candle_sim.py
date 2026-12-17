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
from collections.abc import Iterator, Sequence
import itertools
import logging
import math
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Type, Union, overload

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

logger = logging.getLogger("TradingAgent.IsolatedHarness")


class _CandlePrefixView(Sequence[CandleDict]):
    """Zero-copy read-only prefix view over a candle sequence."""

    __slots__ = ("_base", "_length")

    def __init__(self, base: Sequence[CandleDict], length: int) -> None:
        self._base = base
        self._length = min(max(length, 0), len(base))

    def __len__(self) -> int:
        return self._length

    def __bool__(self) -> bool:
        return self._length > 0

    def __iter__(self) -> Iterator[CandleDict]:
        return itertools.islice(self._base, self._length)

    def __reversed__(self) -> Iterator[CandleDict]:
        return (self._base[idx] for idx in range(self._length - 1, -1, -1))

    @overload
    def __getitem__(self, idx: int) -> CandleDict: ...

    @overload
    def __getitem__(self, idx: slice) -> Sequence[CandleDict]: ...

    def __getitem__(self, idx: int | slice) -> CandleDict | Sequence[CandleDict]:
        if isinstance(idx, slice):
            start, stop, step = idx.indices(self._length)
            if step == 1:
                return self._base[start:stop]
            return [self._base[k] for k in range(start, stop, step)]
        norm_idx = idx + self._length if idx < 0 else idx
        if norm_idx < 0 or norm_idx >= self._length:
            raise IndexError("candle prefix index out of range")
        return self._base[norm_idx]


async def _isolated_harness_candle_sim__run_simulation_on_candles(
    self: "IsolatedStrategyBacktestHarness", candles: List[CandleDict]
) -> HarnessMetrics:
    """Helper to simulate on a pre-sliced list of candles with full clock freezing and resampled HTF."""
    from monika.core.primitives.clock import frozen_time

    if len(candles) < 25:
        return HarnessMetrics(0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0)

    strat_instance = self._get_strategy_instance()
    trade_records: List[StrategyTradeRecord] = []
    trade_returns: List[float] = []
    evaluation_errors = 0
    error_samples: List[str] = []
    parity_equity = float(self.initial_equity)
    parity_sizer = None
    parity_gate = None
    if self.parity_mode:
        from monika.core.container import (
            resolve_shared_position_sizer,
            resolve_shared_risk_gate,
        )

        parity_sizer = resolve_shared_position_sizer(settings=self.settings, mt5_client=None)
        parity_gate = resolve_shared_risk_gate(settings=self.settings, mt5_client=None)

    h4_candles = resample_candles(candles, 4)
    d1_candles = resample_candles(candles, 24)
    h4_idx = 0
    d1_idx = 0

    c_opens = np.array(
        [float(c.get("open") or 0.0) if isinstance(c, dict) else float(c.open) for c in candles],
        dtype=np.float64,
    )
    c_highs = np.array(
        [float(c.get("high") or 0.0) if isinstance(c, dict) else float(c.high) for c in candles],
        dtype=np.float64,
    )
    c_lows = np.array(
        [float(c.get("low") or 0.0) if isinstance(c, dict) else float(c.low) for c in candles],
        dtype=np.float64,
    )
    c_closes = np.array(
        [float(c.get("close") or 0.0) if isinstance(c, dict) else float(c.close) for c in candles],
        dtype=np.float64,
    )
    c_timestamps = np.array(
        [
            int(raw_t.timestamp())
            if isinstance((raw_t := (c.get("time") if isinstance(c, dict) else getattr(c, "time", None))), datetime)
            else 0
            for c in candles
        ],
        dtype=np.int64,
    )

    slice_start = time.monotonic()
    i = 15
    while i < len(candles) - 2:
        if (time.monotonic() - slice_start) >= 0.015:
            await asyncio.sleep(0.005)
            slice_start = time.monotonic()
        current_bar = candles[i]
        cur_time = current_bar.get("time") or datetime.now(timezone.utc)

        while h4_idx < len(h4_candles) and (h4_candles[h4_idx].get("time") or cur_time) <= cur_time:
            h4_idx += 1
        while d1_idx < len(d1_candles) and (d1_candles[d1_idx].get("time") or cur_time) <= cur_time:
            d1_idx += 1

        h1_slice: Sequence[CandleDict] = _CandlePrefixView(candles, i + 1)
        h4_slice: Sequence[CandleDict] = _CandlePrefixView(h4_candles, h4_idx)
        d1_slice: Sequence[CandleDict] = _CandlePrefixView(d1_candles, d1_idx)

        slice_cache: Dict[tuple[str, str], Sequence[CandleDict]] = {
            (self.symbol, "H1"): h1_slice,
            (self.symbol, "M15"): h1_slice,
            (self.symbol, "H4"): h4_slice if h4_slice else h1_slice,
            (self.symbol, "D1"): d1_slice if d1_slice else h1_slice,
        }
        slice_session = ZeroLookaheadSliceSession(slice_cache, as_of_time=cur_time, symbol=self.symbol)

        try:
            with frozen_time(cur_time):
                eval_fn = getattr(strat_instance, "evaluate")
                try:
                    eval_coro = eval_fn(
                        session=slice_session,
                        symbol=self.symbol,
                        settings=self.settings,
                        as_of=cur_time,
                    )
                except TypeError:
                    eval_coro = eval_fn(
                        session=slice_session,
                        symbol=self.symbol,
                        settings=self.settings,
                    )
                sig = await asyncio.wait_for(eval_coro, timeout=5.0)
        except Exception as exc:
            # A strategy that raises must not look like a strategy without an
            # edge: count the error so the caller can refuse to treat the
            # result as evidence.
            evaluation_errors += 1
            if len(error_samples) < 3:
                error_samples.append(f"{type(exc).__name__}: {exc}")
            logger.debug("[IsolatedHarness] Strategy evaluation error at %s: %s", cur_time, exc)
            i += 1
            continue

        if not sig or not sig.valid or sig.direction not in ("buy", "sell"):
            i += 1
            continue

        # Standardized next-bar-open fill semantics (Zero lookahead)
        next_bar = candles[i + 1]
        next_time = (
            next_bar.get("time") or next_bar.get("timestamp")
            if isinstance(next_bar, dict)
            else getattr(next_bar, "timestamp", cur_time)
        ) or cur_time
        base_price = float(next_bar.get("open") or 0.0) if isinstance(next_bar, dict) else float(next_bar.open)
        entry_price = (
            base_price + (self.spread_cost / 2.0) + self.slippage_cost
            if sig.direction == "buy"
            else base_price - (self.spread_cost / 2.0) - self.slippage_cost
        )
        atr = self._calculate_atr(h1_slice, period=14)

        sl, tp = self._resolve_sl_tp(sig, entry_price, atr, strat_instance)
        if sl is None or tp is None:
            if self.fail_fast_on_error:
                return HarnessMetrics(0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0)
            i += 1
            continue

        parity_lots: Optional[float] = None
        if self.parity_mode and parity_sizer is not None and parity_gate is not None:
            from types import SimpleNamespace

            sizing = await parity_sizer.calculate_with_session(
                session=None,
                symbol=self.symbol,
                direction=sig.direction,
                entry_price=entry_price,
                stop_loss=sl,
                take_profit=tp,
                account_equity=parity_equity,
                source_strategy_id=str(getattr(strat_instance, "strategy_id", "unknown") or "unknown"),
                is_paper=True,
                is_backtest=True,
                as_of=cur_time,
            )
            if not sizing.is_valid or sizing.recommended_lots <= 0:
                i += 1
                continue
            lg_analysis = SimpleNamespace(
                symbol=self.symbol,
                decision=sig.direction,
                confluence_score=14,
                confidence=float(sig.confidence or 0.7),
                priced_in_score=3,
                decision_source="isolated_parity",
                source_strategy_id=str(getattr(strat_instance, "strategy_id", "unknown") or "unknown"),
                macro_gate_exempt=bool((getattr(sig, "meta", None) or {}).get("macro_gate_exempt", False)),
                entry_price=entry_price,
                stop_loss=sl,
                take_profit=tp,
            )
            verdict = await parity_gate.check(
                session=None,
                symbol=self.symbol,
                direction=sig.direction,
                sizing=sizing,
                account_equity=parity_equity,
                analysis=lg_analysis,
                as_of=cur_time,
                simulated_equity=parity_equity,
                simulated_positions=[],
                is_backtest=True,
            )
            if not verdict.approved:
                i += 1
                continue
            parity_lots = float(sizing.recommended_lots)

        from monika.core.native.rust_bridge import sim_trade_outcome_f64

        max_eval_bar = min(i + 15, len(candles))
        fast_outcome = sim_trade_outcome_f64(
            direction=1 if sig.direction == "buy" else -1,
            entry_price=entry_price,
            sl=sl,
            tp=tp,
            future_opens=c_opens[i + 1 : max_eval_bar],
            future_highs=c_highs[i + 1 : max_eval_bar],
            future_lows=c_lows[i + 1 : max_eval_bar],
            future_closes=c_closes[i + 1 : max_eval_bar],
            future_timestamps=c_timestamps[i + 1 : max_eval_bar],
            slippage_cost=self.slippage_cost,
            max_hold_bars=14,
        )

        if fast_outcome is not None:
            exit_price = fast_outcome["exit_price"]
            exit_reason = fast_outcome["exit_reason"]
            bars_held = fast_outcome["bars_held"]
            exit_idx = min(i + max(1, bars_held), max_eval_bar - 1)
            exit_bar = candles[exit_idx]
            raw_time = exit_bar.get("time") if isinstance(exit_bar, dict) else getattr(exit_bar, "time", cur_time)
            exit_time = raw_time if isinstance(raw_time, datetime) else cur_time
            ret_equity = round(fast_outcome["equity_return"], 5)
            ret_pct = round(fast_outcome["pnl_pct"], 3)
            r_mult = round(fast_outcome["r_multiple"], 3)
        else:
            exit_price = entry_price
            exit_reason = "time_exit"
            exit_time = cur_time
            bars_held = 0

            for f_idx in range(i + 1, max_eval_bar):
                f_bar = candles[f_idx]
                f_open = float(f_bar.get("open") or 0.0) if isinstance(f_bar, dict) else float(f_bar.open)
                f_high = float(f_bar.get("high") or 0.0) if isinstance(f_bar, dict) else float(f_bar.high)
                f_low = float(f_bar.get("low") or 0.0) if isinstance(f_bar, dict) else float(f_bar.low)
                bars_held += 1
                raw_time = f_bar.get("time") if isinstance(f_bar, dict) else getattr(f_bar, "time", cur_time)
                exit_time = raw_time if isinstance(raw_time, datetime) else cur_time

                if sig.direction == "buy":
                    if f_open <= sl:
                        exit_price = f_open - self.slippage_cost
                        exit_reason = "stop_loss"
                        break
                    if f_low <= sl and f_high >= tp:
                        exit_price = sl - self.slippage_cost
                        exit_reason = "stop_loss"
                        break
                    elif f_low <= sl:
                        exit_price = sl - self.slippage_cost
                        exit_reason = "stop_loss"
                        break
                    elif f_high >= tp:
                        exit_price = tp
                        exit_reason = "take_profit"
                        break
                else:  # sell
                    if f_open >= sl:
                        exit_price = f_open + self.slippage_cost
                        exit_reason = "stop_loss"
                        break
                    if f_high >= sl and f_low <= tp:
                        exit_price = sl + self.slippage_cost
                        exit_reason = "stop_loss"
                        break
                    elif f_high >= sl:
                        exit_price = sl + self.slippage_cost
                        exit_reason = "stop_loss"
                        break
                    elif f_low <= tp:
                        exit_price = tp
                        exit_reason = "take_profit"
                        break
            else:
                last_bar = candles[max_eval_bar - 1]
                exit_price = (
                    float(last_bar.get("close") or 0.0) if isinstance(last_bar, dict) else float(last_bar.close)
                )

            ret_equity, ret_pct, r_mult = self._calculate_trade_pnl(
                direction=sig.direction,
                entry_price=entry_price,
                exit_price=exit_price,
                sl=sl,
            )
        if self.parity_mode and parity_lots is not None:
            from monika.domain.execution.market_friction import MarketFrictionModel

            raw_pips = (
                (exit_price - entry_price) if sig.direction == "buy" else (entry_price - exit_price)
            ) / self.pip_size
            spec = get_instrument_spec(self.symbol)
            c_size = float(getattr(spec, "contract_size", 100000.0) or 100000.0)
            pip_val = MarketFrictionModel.pip_value_per_lot(
                self.symbol,
                pip_size=self.pip_size,
                contract_size=c_size,
                exit_price=exit_price,
            )
            net_usd = raw_pips * pip_val * parity_lots
            bd = MarketFrictionModel.compute_pnl_breakdown(
                net_usd, entry_price, parity_lots, c_size, entry_equity=parity_equity
            )
            parity_equity = max(0.0, parity_equity + float(bd["pnl_usd"] or 0.0))
            eq_pct = float(bd["pnl_equity_pct"] or 0.0)
            ret_equity = round(eq_pct / 100.0, 5)
            ret_pct = round(eq_pct, 3)

        trade_returns.append(ret_equity)
        trade_records.append(
            StrategyTradeRecord(
                symbol=self.symbol,
                direction=sig.direction,
                entry_time=next_time,
                entry_price=entry_price,
                exit_time=exit_time,
                exit_price=exit_price,
                stop_loss=sl,
                take_profit=tp,
                pnl_pct=ret_pct,
                exit_reason=exit_reason,
                bars_held=bars_held,
                confidence=float(sig.confidence or 0.7),
                strategy_id=getattr(strat_instance, "strategy_id", "unknown"),
                r_multiple=r_mult,
            )
        )
        i += max(1, bars_held)

    metrics = self._compute_metrics(trade_returns, trade_records)
    metrics.evaluation_errors = evaluation_errors
    metrics.error_samples = list(error_samples)
    return metrics


def _isolated_harness_candle_sim_generate_markdown_report(
    self: "IsolatedStrategyBacktestHarness", res: Dict[str, Any]
) -> str:
    """Generates an institutional markdown report for harness results."""
    wfe = res.get("overall_wfe", 0.0)
    is_sr = res.get("aggregate_is_sharpe", 0.0)
    oos_sr = res.get("aggregate_oos_sharpe", 0.0)
    dsr = res.get("dsr", 0.0)
    trades = res.get("all_oos_trades", [])
    alpha_val = res.get("alpha_validation")
    strat_name = self.strategy_cls.__name__ if hasattr(self.strategy_cls, "__name__") else str(self.strategy_cls)
    strat_id = getattr(self.strategy_cls, "strategy_id", "unknown")

    wins = sum(1 for t in trades if getattr(t, "pnl_pct", 0.0) > 0)
    win_rate = (wins / len(trades) * 100.0) if trades else 0.0

    lines = [
        f"# Isolated Alpha Evaluation: {strat_name} ({self.symbol})",
        f"**Strategy ID**: `{strat_id}` | **Symbol**: `{self.symbol}`",
        "",
        "## Summary Performance",
        f"- **Walk-Forward Efficiency (WFE)**: `{wfe:.2f}` ({'PASS (>= 0.60)' if wfe >= 0.60 else 'FAIL (< 0.60)'})",
        f"- **Aggregate In-Sample Sharpe**: `{is_sr:.2f}`",
        f"- **Aggregate Out-of-Sample Sharpe**: `{oos_sr:.2f}` ({'PASS (>= 0.50)' if oos_sr >= 0.50 else 'FAIL (< 0.50)'})",
        f"- **Deflated Sharpe Ratio (DSR)**: `{dsr:.2f}` ({'PASS (>= 0.60)' if dsr >= 0.60 else 'FAIL (< 0.60)'})",
        f"- **Total OOS Trades**: `{len(trades)}` (Win Rate: `{win_rate:.1f}%`)",
        f"- **Alpha Validation**: `{'PASS' if alpha_val and getattr(alpha_val, 'passed', False) else 'FAIL'}`",
    ]
    if alpha_val and hasattr(alpha_val, "details"):
        lines.append(f"  - Validation Details: {alpha_val.details}")
    return "\n".join(lines)
