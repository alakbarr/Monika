import asyncio
from collections.abc import Sequence
import logging
import math
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple, Type, Union

if TYPE_CHECKING:
    from monika.application.backtest.isolated_strategy_harness import IsolatedStrategyBacktestHarness


import re as _re
from types import SimpleNamespace
import numpy as np

from monika.application.analysis.strategies.base_strategy import CandleDict, EdgeSignal, EdgeStrategy
from monika.application.backtest.alpha_validation import AlphaValidation, validate_alpha
from monika.application.backtest.isolated_harness_candle_sim import _CandlePrefixView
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
from monika.core.native.rust_bridge import sim_align_timeframes_i64
from monika.domain.market.instrument_identity import is_equity_cfd_symbol, symbol_query_aliases
from monika.domain.ports.backtest_port import BacktestTradeRecord as BacktestTrade, get_backtest_data_port
from monika.domain.risk.position_sizing import get_instrument_spec

from monika.application.backtest.isolated_harness_models import (
    HarnessMetrics,
    StrategyTradeRecord,
    _coerce_candle_dt,
    resample_candles,
)
from monika.application.backtest.isolated_harness_session import ZeroLookaheadSliceSession

logger = logging.getLogger("TradingAgent.IsolatedHarness")


def _isolated_harness_simulation__resolve_sl_tp(
    self: "IsolatedStrategyBacktestHarness",
    sig: EdgeSignal,
    entry_price: float,
    atr: float,
    strat_instance: Optional[EdgeStrategy] = None,
) -> tuple[Optional[float], Optional[float]]:
    """Resolves Stop Loss and Take Profit levels respecting dynamic strategy params.

    Synthetic harness fabrication with ungrounded default multipliers is eliminated.
    If self-contained levels or explicit strategy multipliers are absent, returns (None, None).
    """
    if sig.stop_loss is not None and sig.take_profit is not None:
        return float(sig.stop_loss), float(sig.take_profit)

    sl_mult = None
    tp_mult = None
    if isinstance(sig.meta, dict):
        sl_mult = sig.meta.get("sl_atr_multiplier")
        tp_mult = sig.meta.get("tp_sl_multiplier")
    if sl_mult is None and self.strategy_params:
        sl_mult = self.strategy_params.get("sl_atr_multiplier")
    if tp_mult is None and self.strategy_params:
        tp_mult = self.strategy_params.get("tp_sl_multiplier")
    if sl_mult is None and strat_instance and hasattr(strat_instance, "cfg"):
        sl_mult = strat_instance.cfg.get("sl_atr_multiplier")
    if tp_mult is None and strat_instance and hasattr(strat_instance, "cfg"):
        tp_mult = strat_instance.cfg.get("tp_sl_multiplier")

    if sl_mult is None or tp_mult is None:
        # Self-contained bracket or explicit strategy parameter is mandatory.
        # Never fabricate arbitrary synthetic default brackets.
        return None, None

    sl_atr = float(sl_mult)
    tp_ratio = float(tp_mult)

    sl_dist = atr * sl_atr
    tp_dist = sl_dist * tp_ratio

    if sig.direction == "buy":
        sl = entry_price - sl_dist
        tp = entry_price + tp_dist
    else:
        sl = entry_price + sl_dist
        tp = entry_price - tp_dist

    return sl, tp


def _compute_aligned_lengths(
    primary_ts: np.ndarray,
    candles: Sequence[CandleDict],
    tf_seconds: int,
) -> Optional[np.ndarray]:
    """Precompute slice lengths for each primary bar using closed-bar epoch seconds."""
    sec_ts = np.empty(len(candles), dtype=np.int64)
    prev_t = -1
    for k, bar in enumerate(candles):
        dt = _coerce_candle_dt(bar)
        if dt is None:
            return None
        closed_t = int(dt.timestamp()) + tf_seconds
        if closed_t < prev_t:
            return None
        sec_ts[k] = closed_t
        prev_t = closed_t
    aligned = sim_align_timeframes_i64(primary_ts, sec_ts)
    if aligned is not None:
        return aligned + 1
    return np.searchsorted(sec_ts, primary_ts, side="right").astype(np.int64)


async def _isolated_harness_simulation_run_simulation(
    self: "IsolatedStrategyBacktestHarness",
    session: Any,
    start_date: Optional[datetime] = None,
    end_date: Optional[datetime] = None,
    lookback_candles: int = 1000,
    min_candles: int = 60,
    burn_in_bars: int = 20,
    max_hold_bars: int = 24,
) -> HarnessMetrics:
    """
    Executes zero-lookahead historical bar-by-bar simulation for this strategy.
    Enforces frozen simulated clock per bar stepping to eliminate lookahead bias.
    """
    from zoneinfo import ZoneInfo

    from monika.core.primitives.clock import frozen_time

    strat_instance = self._get_strategy_instance()
    strat_id = str(getattr(strat_instance, "strategy_id", "unknown") or "unknown")
    exec_tf = str(
        getattr(strat_instance, "execution_timeframe", None) or getattr(strat_instance, "entry_timeframe", "H1") or "H1"
    ).upper()
    bar_delta_map = {
        "M15": timedelta(minutes=15),
        "H1": timedelta(hours=1),
        "H4": timedelta(hours=4),
        "D1": timedelta(days=1),
    }
    bar_delta = bar_delta_map.get(exec_tf, timedelta(hours=1))

    h1_candles = await self.fetch_historical_candles(
        session=session,
        timeframe="H1",
        start_date=start_date,
        end_date=end_date,
        limit=lookback_candles,
    )
    m15_candles = await self.fetch_historical_candles(
        session=session,
        timeframe="M15",
        start_date=start_date,
        end_date=end_date,
        limit=lookback_candles * 4,
    )
    h4_candles = await self.fetch_historical_candles(
        session=session,
        timeframe="H4",
        start_date=start_date,
        end_date=end_date,
        limit=max(100, lookback_candles // 4),
    )
    if not h4_candles and h1_candles:
        h4_candles = resample_candles(h1_candles, 4)

    d1_candles = await self.fetch_historical_candles(
        session=session,
        timeframe="D1",
        start_date=start_date,
        end_date=end_date,
        limit=max(260, lookback_candles),
    )
    if not d1_candles and h1_candles:
        d1_candles = resample_candles(h1_candles, 24)

    us500_d1_candles: List[CandleDict] = []
    if is_equity_cfd_symbol(self.symbol) or strat_id == "connors_rsi2_equity":
        us500_d1_candles = await self.fetch_historical_candles(
            session=session,
            timeframe="D1",
            start_date=start_date,
            end_date=end_date,
            limit=max(260, lookback_candles),
            symbol_override="US500",
        )

    if exec_tf == "M15" and m15_candles:
        primary_candles = m15_candles
    elif exec_tf == "H4" and h4_candles:
        primary_candles = h4_candles
    elif exec_tf == "D1" and d1_candles:
        primary_candles = d1_candles
    else:
        primary_candles = h1_candles if h1_candles else (d1_candles or h4_candles or m15_candles)
        if primary_candles is d1_candles and d1_candles:
            bar_delta = timedelta(days=1)

    if len(primary_candles) < min_candles:
        logger.info(
            f"[IsolatedHarness] Insufficient {exec_tf} candles for {self.symbol} "
            f"({len(primary_candles)} < {min_candles}). Returning empty metrics."
        )
        return HarnessMetrics(0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0)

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

    primary_opens = np.array([float(c.open) for c in primary_candles], dtype=np.float64)
    primary_highs = np.array([float(c.high) for c in primary_candles], dtype=np.float64)
    primary_lows = np.array([float(c.low) for c in primary_candles], dtype=np.float64)
    primary_closes = np.array([float(c.close) for c in primary_candles], dtype=np.float64)
    primary_timestamps = np.array(
        [int(dt.timestamp()) if (dt := _coerce_candle_dt(c)) is not None else 0 for c in primary_candles],
        dtype=np.int64,
    )

    primary_all_valid = bool(
        len(primary_timestamps) > 0
        and np.all(primary_timestamps > 0)
        and np.all(primary_timestamps[1:] >= primary_timestamps[:-1])
    )
    mtf_specs: Tuple[Tuple[str, Sequence[CandleDict], int], ...] = (
        ("m15", m15_candles, 900),
        ("h1", h1_candles, 3600),
        ("h4", h4_candles, 14400),
        ("d1", d1_candles, 86400),
        ("us500", us500_d1_candles, 86400),
    )
    mtf_indices: Dict[str, int] = {key: 0 for key, _, _ in mtf_specs}
    mtf_lens: Dict[str, Optional[np.ndarray]] = {
        key: _compute_aligned_lengths(primary_timestamps, c_list, tf_sec) if (primary_all_valid and c_list) else None
        for key, c_list, tf_sec in mtf_specs
    }

    slice_start = time.monotonic()
    ny_tz = ZoneInfo("America/New_York")
    i = burn_in_bars

    while i < len(primary_candles) - 5:
        if (time.monotonic() - slice_start) >= 0.015:
            await asyncio.sleep(0.005)
            slice_start = time.monotonic()
        current_bar = primary_candles[i]
        cur_time = _coerce_candle_dt(current_bar) or datetime.now(timezone.utc)
        next_bar = primary_candles[i + 1]
        next_dt = _coerce_candle_dt(next_bar)

        # Equity D1 strategies evaluate at NYSE cash open (09:35 ET) on day i+1 using closed D1 bars <= i
        eval_time = cur_time
        slice_cutoff = cur_time
        if exec_tf == "D1" and strat_id == "connors_rsi2_equity" and next_dt is not None:
            eval_et = datetime(
                next_dt.year,
                next_dt.month,
                next_dt.day,
                9,
                35,
                tzinfo=ny_tz,
            )
            eval_time = eval_et.astimezone(timezone.utc)
            slice_cutoff = cur_time

        for key, c_list, tf_sec in mtf_specs:
            pre = mtf_lens[key]
            if pre is not None:
                mtf_indices[key] = int(pre[i])
            else:
                cur_pos = mtf_indices[key]
                c_len = len(c_list)
                tf_delta = timedelta(seconds=tf_sec)
                while (
                    cur_pos < c_len and (_coerce_candle_dt(c_list[cur_pos]) or slice_cutoff) + tf_delta <= slice_cutoff
                ):
                    cur_pos += 1
                mtf_indices[key] = cur_pos

        prim_slice: Sequence[CandleDict] = _CandlePrefixView(primary_candles, i + 1)
        h1_slice = _CandlePrefixView(h1_candles, mtf_indices["h1"]) if h1_candles else prim_slice
        m15_slice = _CandlePrefixView(m15_candles, mtf_indices["m15"]) if m15_candles else prim_slice
        h4_slice = _CandlePrefixView(h4_candles, mtf_indices["h4"]) if h4_candles else prim_slice
        d1_slice = _CandlePrefixView(d1_candles, mtf_indices["d1"]) if d1_candles else prim_slice

        slice_cache: Dict[tuple[str, str], Sequence[CandleDict]] = {
            (self.symbol, "H1"): h1_slice,
            (self.symbol, "M15"): m15_slice,
            (self.symbol, "H4"): h4_slice,
            (self.symbol, "D1"): d1_slice,
        }
        if us500_d1_candles:
            slice_cache[("US500", "D1")] = _CandlePrefixView(us500_d1_candles, mtf_indices["us500"])

        slice_session = ZeroLookaheadSliceSession(slice_cache, as_of_time=eval_time, symbol=self.symbol)

        sig: Optional[EdgeSignal] = None
        try:
            # Freeze clock deterministically at historical bar time
            with frozen_time(eval_time):
                eval_fn = getattr(strat_instance, "evaluate")
                try:
                    eval_coro = eval_fn(
                        session=slice_session,
                        symbol=self.symbol,
                        settings=self.settings,
                        as_of=eval_time,
                    )
                except TypeError:
                    eval_coro = eval_fn(
                        session=slice_session,
                        symbol=self.symbol,
                        settings=self.settings,
                    )
                sig = await asyncio.wait_for(eval_coro, timeout=5.0)
        except Exception as e:
            logger.debug(f"[IsolatedHarness] Evaluation exception at bar {i} for {self.symbol}: {e}")
            evaluation_errors += 1
            if len(error_samples) < 3:
                error_samples.append(f"{type(e).__name__}: {e}")
            if self.fail_fast_on_error:
                return HarnessMetrics(0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0)
            i += 1
            continue

        if sig is not None and not isinstance(sig, EdgeSignal):
            if self.fail_fast_on_error:
                return HarnessMetrics(0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0)
            i += 1
            continue

        if sig is not None and ("error" in getattr(sig, "tags", []) or "evaluation_error" in getattr(sig, "tags", [])):
            if self.fail_fast_on_error:
                return HarnessMetrics(0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0)
            i += 1
            continue

        if not sig or not sig.valid or sig.direction not in ("buy", "sell"):
            i += 1
            continue

        # Standardized next-bar-open fill semantics (Zero lookahead)
        # Signal formed on close of bar i is filled at open of bar i+1
        next_bar = primary_candles[i + 1]
        next_time = next_bar.get("time") or cur_time
        base_price = float(next_bar.open)
        eff_spread_cost = self.spread_cost
        eff_slippage_cost = self.slippage_cost
        if self.parity_mode:
            from monika.domain.execution.market_friction import MarketFrictionModel, default_friction_for_symbol

            base_f = default_friction_for_symbol(self.symbol)
            s_mult = (
                MarketFrictionModel.session_spread_multiplier(next_time) if isinstance(next_time, datetime) else 1.0
            )
            eff_spread_cost = base_f["spread_pips"] * s_mult * self.pip_size
            eff_slippage_cost = base_f["slippage_pips"] * self.pip_size
        if sig.direction == "buy":
            entry_price = base_price + (eff_spread_cost / 2.0) + eff_slippage_cost
        else:
            entry_price = base_price - (eff_spread_cost / 2.0) - eff_slippage_cost

        atr = self._calculate_atr(prim_slice, period=14)

        # Resolve Stop Loss and Take Profit
        sl, tp = self._resolve_sl_tp(sig, entry_price, atr, strat_instance)
        if sl is None or tp is None:
            if self.fail_fast_on_error:
                logger.debug(f"[IsolatedHarness] Signal without SL/TP rejected under fail_fast for {self.symbol}")
                return HarnessMetrics(0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0)
            logger.debug(f"[IsolatedHarness] Signal without SL/TP rejected for {self.symbol}")
            i += 1
            continue

        parity_lots: Optional[float] = None
        if self.parity_mode and parity_sizer is not None and parity_gate is not None:
            from types import SimpleNamespace

            sizing = await parity_sizer.calculate_with_session(
                session=session,
                symbol=self.symbol,
                direction=sig.direction,
                entry_price=entry_price,
                stop_loss=sl,
                take_profit=tp,
                account_equity=parity_equity,
                source_strategy_id=str(getattr(strat_instance, "strategy_id", "unknown") or "unknown"),
                is_paper=True,
                is_backtest=True,
                as_of=eval_time,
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
                session=session,
                symbol=self.symbol,
                direction=sig.direction,
                sizing=sizing,
                account_equity=parity_equity,
                analysis=lg_analysis,
                as_of=eval_time,
                simulated_equity=parity_equity,
                simulated_positions=[],
                is_backtest=True,
            )
            if not verdict.approved:
                i += 1
                continue
            parity_lots = float(sizing.recommended_lots)

        # Forward bar-by-bar outcome simulation with conservative intra-bar sequencing and gap modeling
        from monika.core.native.rust_bridge import sim_trade_outcome_f64

        end_eval_idx = (i + 1 + max_hold_bars) if max_hold_bars > 0 else len(primary_opens)
        fast_outcome = sim_trade_outcome_f64(
            direction=1 if sig.direction == "buy" else -1,
            entry_price=entry_price,
            sl=sl,
            tp=tp,
            future_opens=primary_opens[i + 1 : end_eval_idx],
            future_highs=primary_highs[i + 1 : end_eval_idx],
            future_lows=primary_lows[i + 1 : end_eval_idx],
            future_closes=primary_closes[i + 1 : end_eval_idx],
            future_timestamps=primary_timestamps[i + 1 : end_eval_idx],
            slippage_cost=self.slippage_cost,
            max_hold_bars=max_hold_bars,
        )

        if fast_outcome is not None:
            exit_price = fast_outcome["exit_price"]
            exit_reason = fast_outcome["exit_reason"]
            bars_held = fast_outcome["bars_held"]
            exit_idx = min(i + max(1, bars_held), len(primary_candles) - 1)
            exit_time = _coerce_candle_dt(primary_candles[exit_idx]) or (eval_time + bar_delta * bars_held)
            ret_equity = round(fast_outcome["equity_return"], 5)
            ret_pct = round(fast_outcome["pnl_pct"], 3)
            r_mult = round(fast_outcome["r_multiple"], 3)
        else:
            exit_price = entry_price
            exit_reason = "time_exit"
            exit_time = eval_time
            bars_held = 0

            max_eval_bar = min(i + max_hold_bars + 1, len(primary_candles))
            for f_idx in range(i + 1, max_eval_bar):
                f_bar = primary_candles[f_idx]
                f_open = float(f_bar.open)
                f_high = float(f_bar.high)
                f_low = float(f_bar.low)
                bars_held += 1
                exit_time = _coerce_candle_dt(f_bar) or (eval_time + bar_delta * bars_held)

                if sig.direction == "buy":
                    # Gap open past stop loss
                    if f_open <= sl:
                        exit_price = f_open - self.slippage_cost
                        exit_reason = "stop_loss"
                        break
                    # Intra-bar collision: conservative worst-case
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
                    # Gap open past stop loss
                    if f_open >= sl:
                        exit_price = f_open + self.slippage_cost
                        exit_reason = "stop_loss"
                        break
                    # Intra-bar collision: conservative worst-case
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
                last_held_bar = primary_candles[max_eval_bar - 1]
                exit_price = float(last_held_bar.close)
                exit_reason = "time_exit"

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
                entry_price=round(entry_price, 5),
                exit_time=exit_time,
                exit_price=round(exit_price, 5),
                stop_loss=round(sl, 5),
                take_profit=round(tp, 5),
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
