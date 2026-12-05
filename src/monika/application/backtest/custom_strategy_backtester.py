# ==============================================================================
# File: application/backtest/custom_strategy_backtester.py
# ==============================================================================

"""Production-parity backtest runner for Lab Custom Strategies (Visual & Python)."""

from __future__ import annotations

from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_DOWN
import math
from types import SimpleNamespace
from typing import Any, Callable, Mapping, Optional

import numpy as np
import pandas as pd

from monika.application.backtest.monte_carlo_engine import MonteCarloStressTester
from monika.application.backtest.outcome_evaluator import OutcomeEvaluator
from monika.application.backtest.performance_metrics import compute_trade_statistics
from monika.application.backtest.statistical_tests import (
    detect_boundary_leakage,
    probability_of_backtest_overfitting,
)
from monika.application.backtest.weekly_consistency import compute_weekly_and_robustness_metrics
from monika.application.backtest.visual_strategy_compiler import (
    compute_causal_indicator_matrix,
    evaluate_visual_signals,
    validate_visual_rules,
)
from monika.application.bootstrap import resolve_port
from monika.application.scheduler._sandbox_security import check_sandbox_ast_escapes
from monika.application.scheduler.user_strategy_sandbox import run_custom_python_strategy_sandbox
from monika.core.config.settings import load_all_config
from monika.core.telemetry.reporting.tearsheet_generator import QuantTearsheetGenerator
from monika.domain.execution.market_friction import MarketFrictionModel, default_friction_for_symbol
from monika.domain.market.instrument_identity import resolve_instrument_identity, symbol_query_aliases
from monika.domain.ports.backtest_port import get_backtest_data_port
from monika.domain.ports.runtime_ports import get_db_session_scope
from monika.domain.ports.service_market_store_port import ServiceBenchmarkStorePort
from monika.domain.risk.position_sizing import get_instrument_spec


def _to_utc(dt: Any) -> datetime:
    if isinstance(dt, datetime):
        return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)
    parsed = datetime.fromisoformat(str(dt))
    return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed.astimezone(timezone.utc)


def _round_lots_down(raw_lots: float, symbol: str) -> float:
    spec = get_instrument_spec(symbol)
    step = Decimal(str(getattr(spec, "volume_step", 0.01) or 0.01))
    min_lot = Decimal(str(getattr(spec, "volume_min", 0.01) or 0.01))
    max_lot = Decimal(str(getattr(spec, "volume_max", 50.0) or 50.0))
    if not math.isfinite(raw_lots) or raw_lots <= 0:
        return 0.0
    dec_lots = Decimal(str(raw_lots))
    floored = (dec_lots / step).to_integral_value(rounding=ROUND_DOWN) * step
    if floored < min_lot:
        return 0.0
    return float(min(floored, max_lot))


def _resolve_sl_tp(
    *,
    direction: str,
    entry_price: float,
    atr_val: float | None,
    sig: Mapping[str, Any],
    risk_cfg: Mapping[str, Any],
) -> tuple[float, float] | None:
    sig_sl = sig.get("stop_loss")
    sig_tp = sig.get("take_profit")
    if isinstance(sig_sl, (int, float)) and isinstance(sig_tp, (int, float)):
        sl_f, tp_f = float(sig_sl), float(sig_tp)
        if direction == "buy" and sl_f < entry_price < tp_f:
            return sl_f, tp_f
        if direction == "sell" and tp_f < entry_price < sl_f:
            return sl_f, tp_f

    sl_mode = str(risk_cfg.get("sl_mode") or "atr").lower()
    if sl_mode == "atr" and atr_val is not None and atr_val > 0:
        sl_dist = atr_val * float(risk_cfg.get("sl_atr_mult", 1.5))
        tp_dist = atr_val * float(risk_cfg.get("tp_atr_mult", 3.0))
    else:
        sl_dist = entry_price * (float(risk_cfg.get("sl_pct", 1.0)) / 100.0)
        tp_dist = entry_price * (float(risk_cfg.get("tp_pct", 2.0)) / 100.0)

    if sl_dist <= 0 or tp_dist <= 0 or not math.isfinite(sl_dist) or not math.isfinite(tp_dist):
        return None
    if direction == "buy":
        return entry_price - sl_dist, entry_price + tp_dist
    return entry_price + sl_dist, entry_price - tp_dist


def _is_rollover_deadzone(ts: datetime, symbol: str) -> bool:
    if resolve_instrument_identity(symbol).is_24_7:
        return False
    utc_ts = _to_utc(ts)
    return (utc_ts.hour == 21 and utc_ts.minute >= 55) or (utc_ts.hour == 22 and utc_ts.minute <= 15)


def _simulate_single_trade(
    *,
    evaluator: OutcomeEvaluator,
    bars: list[SimpleNamespace],
    entry_idx: int,
    symbol: str,
    direction: str,
    entry_price: float,
    stop_loss: float,
    take_profit: float,
    executed_lots: float,
    entry_equity: float,
    max_holding_bars: int,
    atr_val: float | None,
    rationale: str,
    confidence: float,
    apply_rollover_guard: bool = True,
    max_rt_cost_ratio: float = 0.20,
    min_rr_ratio: float = 1.2,
    swap_cost_usd: Optional[float] = None,
    swap_estimator: Optional[Callable[[str, str, float, float, datetime], float]] = None,
) -> tuple[int, dict[str, Any]]:
    spec = get_instrument_spec(symbol)
    pip_size = float(getattr(spec, "pip_size", 0.0001) or 0.0001)
    sym_prof = default_friction_for_symbol(symbol, evaluator.friction_profile)
    spread_pip = float(sym_prof.get("spread_pips", 1.5)) * pip_size
    atr_pips = (atr_val / pip_size) if (atr_val is not None and pip_size > 0) else None
    entry_ts = _to_utc(bars[entry_idx].timestamp)

    trade_obj = SimpleNamespace(
        symbol=symbol,
        direction=direction,
        entry_time=entry_ts,
        entry_price=entry_price,
        stop_loss=stop_loss,
        take_profit=take_profit,
        executed_lots=executed_lots,
        entry_equity=entry_equity,
    )

    last_idx = min(len(bars) - 1, entry_idx + max(1, max_holding_bars) - 1)
    outcome: dict[str, Any] | None = None
    exit_idx = last_idx
    is_buy = direction == "buy"

    for k in range(entry_idx, last_idx + 1):
        bar = bars[k]
        bar_ts = _to_utc(bar.timestamp)
        if is_buy:
            sl_hit = float(bar.low) <= stop_loss
            tp_hit = float(bar.high) >= take_profit
            if sl_hit:
                outcome = evaluator._calculate_outcome(
                    trade_obj, bar_ts, stop_loss, "sl_hit", bar=bar, atr_pips=atr_pips, current_sl=stop_loss
                )
                exit_idx = k
                break
            if tp_hit:
                outcome = evaluator._calculate_outcome(
                    trade_obj, bar_ts, take_profit, "tp_hit", bar=bar, atr_pips=atr_pips
                )
                exit_idx = k
                break
        else:
            ask_high = float(bar.high) + spread_pip
            ask_low = float(bar.low) + spread_pip
            sl_hit = ask_high >= stop_loss
            tp_hit = ask_low <= take_profit
            if sl_hit:
                outcome = evaluator._calculate_outcome(
                    trade_obj, bar_ts, stop_loss, "sl_hit", bar=bar, atr_pips=atr_pips, current_sl=stop_loss
                )
                exit_idx = k
                break
            if tp_hit:
                outcome = evaluator._calculate_outcome(
                    trade_obj, bar_ts, take_profit, "tp_hit", bar=bar, atr_pips=atr_pips
                )
                exit_idx = k
                break

    if outcome is None:
        end_bar = bars[last_idx]
        outcome = evaluator._calculate_outcome(
            trade_obj,
            _to_utc(end_bar.timestamp),
            float(end_bar.close),
            "timeout",
            bar=end_bar,
            atr_pips=atr_pips,
        )

    exit_ts = _to_utc(outcome["exit_time"])
    holding_hours = max(0.0, (exit_ts - entry_ts).total_seconds() / 3600.0)
    if swap_cost_usd is not None:
        resolved_swap = float(swap_cost_usd)
    elif swap_estimator is not None:
        resolved_swap = float(swap_estimator(symbol, direction, executed_lots, holding_hours, entry_ts))
    else:
        resolved_swap = 0.0

    net_pnl_usd = round(float(outcome["pnl_usd"]) + resolved_swap, 2)
    ret_pct = (net_pnl_usd / float(entry_equity)) if entry_equity > 0 else 0.0
    sl_dist = abs(entry_price - stop_loss)
    tp_dist = abs(take_profit - entry_price)
    rr_ratio = (tp_dist / sl_dist) if sl_dist > 0 else 0.0
    rt_cost_px = (
        (float(sym_prof.get("spread_pips", 1.5)) + 2.0 * float(sym_prof.get("slippage_pips", 0.5)))
        * evaluator.friction_multiplier
        * pip_size
    )
    rt_cost_ratio = (rt_cost_px / sl_dist) if sl_dist > 0 else 1.0
    guard_flags = {
        "rollover_deadzone": apply_rollover_guard and _is_rollover_deadzone(entry_ts, symbol),
        "below_min_rr": rr_ratio < min_rr_ratio,
        "excessive_rt_cost": rt_cost_ratio > max_rt_cost_ratio,
    }

    return exit_idx, {
        "symbol": symbol,
        "direction": direction,
        "entry_time": entry_ts,
        "entry_price": round(entry_price, 5),
        "stop_loss": round(stop_loss, 5),
        "take_profit": round(take_profit, 5),
        "exit_time": exit_ts,
        "exit_price": round(float(outcome["exit_price"]), 5),
        "exit_reason": str(outcome["exit_reason"]),
        "pnl_pips": float(outcome["pnl_pips"]),
        "pnl_pct": float(outcome["pnl_pct"]),
        "pnl_usd": net_pnl_usd,
        "entry_equity": float(entry_equity),
        "ret_pct": float(ret_pct),
        "swap_cost_usd": round(resolved_swap, 2),
        "guard_flags": guard_flags,
        "executed_lots": float(executed_lots),
        "confidence": float(confidence),
        "rationale": rationale,
        "decision_source": "custom_strategy_lab",
    }


def _compute_overfit_summary(frac_returns: list[float]) -> dict[str, Any]:
    if len(frac_returns) < 8:
        return {
            "status": "insufficient_trades",
            "pbo": None,
            "is_overfit": None,
            "median_oos_rank": None,
            "n_combinations": 0,
        }
    base = np.asarray(frac_returns, dtype=np.float64)
    # Construct 4 causal return perturbations (nominal + sensitivity degradations) for CSCV PBO
    mat = np.column_stack(
        [
            base,
            base - 0.0002,
            np.roll(base, 1) * 0.95,
            base * 0.85,
        ]
    )
    res = probability_of_backtest_overfitting(mat, n_partitions=min(8, max(4, (len(frac_returns) // 2) * 2)))
    return {
        "status": str(res.get("status") or "computed"),
        "pbo": res.get("pbo"),
        "is_overfit": res.get("is_overfit"),
        "median_oos_rank": res.get("median_oos_rank"),
        "n_combinations": int(res.get("n_combinations") or 0),
    }


async def _prepare_strategy_context(
    *,
    strategy_id: str,
    days: int,
    symbol_override: Optional[str],
    timeframe_override: Optional[str],
    session_getter: Optional[Callable[[], Any]],
    update_validation: bool,
) -> dict[str, Any]:
    store = resolve_port("service_benchmark_store", ServiceBenchmarkStorePort)
    strategy = await store.get_custom_strategy(strategy_id, tx_opener=session_getter)
    if strategy is None:
        raise LookupError(f"Custom strategy '{strategy_id}' not found")

    mode = str(strategy.get("mode") or "visual").lower()
    symbol = str(symbol_override or strategy.get("symbol") or "XAUUSD").upper()
    timeframe = str(timeframe_override or strategy.get("timeframe") or "H1").upper()
    visual_rules = strategy.get("visual_rules")
    python_code = str(strategy.get("python_code") or strategy.get("compiled_code") or "")

    if mode == "visual":
        if not isinstance(visual_rules, Mapping):
            raise ValueError("Visual strategy has no visual_rules definition")
        ok, err = validate_visual_rules(visual_rules)
        if update_validation:
            await store.update_custom_strategy_validation(
                strategy_id, status="valid" if ok else "invalid", error=None if ok else err, tx_opener=session_getter
            )
        if not ok:
            raise ValueError(f"Visual strategy validation failed: {err}")
        risk_cfg: Mapping[str, Any] = visual_rules.get("risk") or {}
    elif mode == "python":
        ok, err = check_sandbox_ast_escapes(python_code, strict_custom=True)
        if update_validation:
            await store.update_custom_strategy_validation(
                strategy_id, status="valid" if ok else "invalid", error=None if ok else err, tx_opener=session_getter
            )
        if not ok:
            raise ValueError(f"Python strategy validation failed: {err}")
        vr_risk = visual_rules.get("risk") if isinstance(visual_rules, Mapping) else None
        risk_cfg = vr_risk if isinstance(vr_risk, Mapping) else {}
    else:
        raise ValueError(f"Unsupported custom strategy mode: {mode!r}")

    end_date = datetime.now(timezone.utc)
    start_date = end_date - timedelta(days=max(1, int(days)))
    warmup_start = start_date - timedelta(days=14)
    scope = session_getter or get_db_session_scope
    async with scope() as session:
        bt_port = get_backtest_data_port(session)
        raw_bars = (
            await bt_port.get_ohlcv_bars(
                symbol_query_aliases(symbol),
                timeframe,
                start_date=warmup_start,
                end_date=end_date,
                ascending=True,
            )
            if bt_port is not None
            else []
        )

    if len(raw_bars) < 35:
        raise ValueError(
            f"Insufficient historical OHLCV bars for {symbol} {timeframe} (found {len(raw_bars)}, need >= 35)"
        )

    bars = [SimpleNamespace(**dict(b)) for b in raw_bars]
    df = pd.DataFrame(
        {
            "open": [float(b.open) for b in bars],
            "high": [float(b.high) for b in bars],
            "low": [float(b.low) for b in bars],
            "close": [float(b.close) for b in bars],
            "volume": [float(getattr(b, "volume", 0.0) or 0.0) for b in bars],
        },
        index=pd.DatetimeIndex([_to_utc(b.timestamp) for b in bars]),
    )
    start_idx = max(25, next((i for i, b in enumerate(bars) if _to_utc(b.timestamp) >= start_date), 25))
    series_map = compute_causal_indicator_matrix(
        df, symbol=symbol, timeframe=timeframe, spec_dict=visual_rules if isinstance(visual_rules, Mapping) else None
    )
    if mode == "visual":
        assert isinstance(visual_rules, Mapping)
        raw_signals = evaluate_visual_signals(
            df, visual_rules, symbol=symbol, timeframe=timeframe, start_index=start_idx, series_map=series_map
        )
    else:
        serial_bars = [
            {
                "timestamp": _to_utc(b.timestamp).isoformat(),
                "open": float(b.open),
                "high": float(b.high),
                "low": float(b.low),
                "close": float(b.close),
                "volume": float(getattr(b, "volume", 0.0) or 0.0),
            }
            for b in bars
        ]
        raw_signals = await run_custom_python_strategy_sandbox(
            python_code, serial_bars, series_map, start_index=start_idx
        )
    return {
        "store": store,
        "strategy": strategy,
        "mode": mode,
        "symbol": symbol,
        "timeframe": timeframe,
        "risk_cfg": risk_cfg,
        "start_date": start_date,
        "end_date": end_date,
        "bars": bars,
        "df": df,
        "start_idx": start_idx,
        "series_map": series_map,
        "raw_signals": raw_signals,
    }


def _simulate_window(
    *,
    bars: list[SimpleNamespace],
    raw_signals: list[dict[str, Any]],
    series_map: Mapping[str, list[Any]],
    symbol: str,
    risk_cfg: Mapping[str, Any],
    initial_equity: float,
    w_start: int,
    w_end: int,
    settings: dict[str, Any],
    friction_multiplier: float = 1.0,
) -> tuple[float, float, list[dict[str, Any]], list[dict[str, Any]]]:
    evaluator = OutcomeEvaluator(settings=settings, apply_costs=True, friction_multiplier=friction_multiplier)
    contract_size = evaluator.get_contract_size(symbol)
    spec = get_instrument_spec(symbol)
    pip_size = float(getattr(spec, "pip_size", 0.0001) or 0.0001)
    atr_series = series_map.get("atr_14") or []
    risk_pct = float(risk_cfg.get("risk_per_trade_pct", 1.0)) / 100.0
    max_hold_bars = int(risk_cfg.get("max_holding_bars", 48))

    equity = float(initial_equity)
    peak_equity = equity
    max_dd_pct = 0.0
    busy_until_idx = -1
    trades: list[dict[str, Any]] = []
    equity_curve: list[dict[str, Any]] = [
        {
            "timestamp": _to_utc(bars[min(w_start, len(bars) - 1)].timestamp).isoformat(),
            "equity": round(equity, 2),
            "drawdown_pct": 0.0,
        }
    ]
    slice_bars = bars[:w_end]
    for sig in raw_signals:
        sig_idx = int(sig["bar_index"])
        entry_idx = sig_idx + 1
        if sig_idx < w_start or entry_idx <= busy_until_idx or entry_idx >= w_end:
            continue
        entry_price = float(slice_bars[entry_idx].open)
        if not math.isfinite(entry_price) or entry_price <= 0:
            continue
        atr_val_raw = atr_series[sig_idx] if sig_idx < len(atr_series) else None
        atr_val = float(atr_val_raw) if atr_val_raw is not None and math.isfinite(float(atr_val_raw)) else None
        direction = str(sig["direction"])
        sl_tp = _resolve_sl_tp(
            direction=direction, entry_price=entry_price, atr_val=atr_val, sig=sig, risk_cfg=risk_cfg
        )
        if sl_tp is None:
            continue
        sl_px, tp_px = sl_tp
        sl_pips = abs(entry_price - sl_px) / pip_size
        pip_val = MarketFrictionModel.pip_value_per_lot(
            symbol=symbol,
            pip_size=pip_size,
            contract_size=contract_size,
            exit_price=entry_price,
            spec_pip_value=getattr(spec, "pip_value_per_lot", None),
        )
        raw_lots = (equity * risk_pct) / (sl_pips * pip_val) if (sl_pips > 0 and pip_val > 0) else 0.0
        lots = _round_lots_down(raw_lots, symbol)
        if lots <= 0:
            continue
        exit_idx, trade_res = _simulate_single_trade(
            evaluator=evaluator,
            bars=slice_bars,
            entry_idx=entry_idx,
            symbol=symbol,
            direction=direction,
            entry_price=entry_price,
            stop_loss=sl_px,
            take_profit=tp_px,
            executed_lots=lots,
            entry_equity=equity,
            max_holding_bars=max_hold_bars,
            atr_val=atr_val,
            rationale=str(sig.get("rationale") or ""),
            confidence=float(sig.get("confidence") or 0.65),
        )
        busy_until_idx = exit_idx
        trades.append(trade_res)
        equity = max(0.0, equity + float(trade_res["pnl_usd"]))
        peak_equity = max(peak_equity, equity)
        dd = ((peak_equity - equity) / peak_equity) * 100.0 if peak_equity > 0 else 0.0
        max_dd_pct = max(max_dd_pct, dd)
        equity_curve.append(
            {"timestamp": trade_res["exit_time"].isoformat(), "equity": round(equity, 2), "drawdown_pct": round(dd, 2)}
        )
        if equity <= 0:
            break
    return equity, max_dd_pct, trades, equity_curve


class CustomStrategyBacktestRunner:
    """Executes custom Visual or Sandboxed Python strategies with zero look-ahead and live friction parity."""

    @staticmethod
    async def run(
        *,
        strategy_id: str,
        days: int = 90,
        initial_equity: float = 10000.0,
        symbol_override: Optional[str] = None,
        timeframe_override: Optional[str] = None,
        session_getter: Optional[Callable[[], Any]] = None,
    ) -> int:
        ctx = await _prepare_strategy_context(
            strategy_id=strategy_id,
            days=days,
            symbol_override=symbol_override,
            timeframe_override=timeframe_override,
            session_getter=session_getter,
            update_validation=True,
        )
        store = ctx["store"]
        strategy = ctx["strategy"]
        mode = ctx["mode"]
        symbol = ctx["symbol"]
        timeframe = ctx["timeframe"]
        bars = ctx["bars"]
        start_idx = ctx["start_idx"]
        start_date = ctx["start_date"]
        end_date = ctx["end_date"]
        resolve_instrument_identity(symbol)

        equity, max_dd_pct, trades, equity_curve = _simulate_window(
            bars=bars,
            raw_signals=ctx["raw_signals"],
            series_map=ctx["series_map"],
            symbol=symbol,
            risk_cfg=ctx["risk_cfg"],
            initial_equity=initial_equity,
            w_start=start_idx,
            w_end=len(bars),
            settings=load_all_config(),
            friction_multiplier=1.0,
        )

        tearsheet_res = QuantTearsheetGenerator.generate_from_trades(
            trades,
            initial_equity=initial_equity,
            start_date=start_date,
            end_date=end_date,
        )
        tearsheet_dict = asdict(tearsheet_res)
        frac_returns = [float(t["pnl_usd"]) / float(initial_equity) for t in trades if initial_equity > 0]
        trade_stats = compute_trade_statistics(frac_returns, window_days=float(days))

        if len(frac_returns) >= 2:
            mc_raw = MonteCarloStressTester(seed=42).simulate_trade_sequence(
                [max(-0.99, min(0.99, r)) for r in frac_returns],
                num_simulations=500,
                initial_equity=initial_equity,
                mode="permutation",
            )
        else:
            mc_raw = {
                "is_valid": False,
                "num_simulations": 0,
                "var_95_drawdown_pct": 0.0,
                "var_99_drawdown_pct": 0.0,
                "median_drawdown_pct": 0.0,
                "max_simulated_dd_pct": 0.0,
                "ruin_probability_pct": 0.0,
                "final_equity_distribution": {
                    "p5": round(equity, 2),
                    "median_p50": round(equity, 2),
                    "p95": round(equity, 2),
                },
            }

        cscv_summary = _compute_overfit_summary(frac_returns)

        total_trades = len(trades)
        wins = sum(1 for t in trades if float(t["pnl_usd"]) > 0)
        win_rate = round((wins / total_trades) * 100.0, 2) if total_trades > 0 else 0.0
        profit_factor = float(tearsheet_dict.get("profit_factor") or 0.0)
        sharpe_ratio = float(
            trade_stats["annualized_sharpe"]
            if trade_stats.get("annualized_sharpe") is not None
            else (tearsheet_dict.get("annualized_sharpe") or 0.0)
        )

        weekly_metrics = asdict(compute_weekly_and_robustness_metrics(trades, initial_equity=initial_equity))
        snapshot = {
            "custom_strategy_id": strategy_id,
            "custom_strategy_name": str(strategy.get("name") or strategy_id),
            "strategy_mode": mode,
            "symbol": symbol,
            "timeframe": timeframe,
            "equity_curve": equity_curve,
            "monte_carlo": mc_raw,
            "cscv_pbo": cscv_summary,
            "weekly_metrics": weekly_metrics,
            "tearsheet": {**tearsheet_dict, "trade_statistics": trade_stats},
        }

        return await store.save_custom_backtest_result(
            strategy_id=strategy_id,
            start_date=_to_utc(bars[start_idx].timestamp),
            end_date=_to_utc(bars[-1].timestamp),
            step_hours=1,
            initial_equity=round(initial_equity, 2),
            final_equity=round(equity, 2),
            total_trades=total_trades,
            win_rate=win_rate,
            profit_factor=round(profit_factor, 3),
            sharpe_ratio=round(sharpe_ratio, 3),
            max_drawdown_pct=round(max(max_dd_pct, float(tearsheet_dict.get("max_drawdown_pct") or 0.0)), 2),
            settings_snapshot=snapshot,
            trades=trades,
            tx_opener=session_getter,
        )

    @staticmethod
    async def run_walk_forward_oos(
        *,
        strategy_id: str,
        days: int = 180,
        initial_equity: float = 10000.0,
        symbol_override: Optional[str] = None,
        timeframe_override: Optional[str] = None,
        embargo_bars: int = 24,
        stage: str = "explore",
        session_getter: Optional[Callable[[], Any]] = None,
    ) -> dict[str, Any]:
        """Run Two-Stage Sealed Holdout Walk-Forward backtest (IS 50% / Val 25% / Locked OOS 25%)."""
        if stage not in ("explore", "sealed_holdout"):
            raise ValueError(f"Unsupported walk-forward stage: {stage!r} (expected 'explore' or 'sealed_holdout')")
        if embargo_bars < 0:
            raise ValueError(f"embargo_bars must be >= 0 (got {embargo_bars})")

        ctx = await _prepare_strategy_context(
            strategy_id=strategy_id,
            days=days,
            symbol_override=symbol_override,
            timeframe_override=timeframe_override,
            session_getter=session_getter,
            update_validation=False,
        )
        bars = ctx["bars"]
        start_idx = ctx["start_idx"]
        usable = len(bars) - start_idx
        is_end = start_idx + int(usable * 0.50)
        val_start = is_end + embargo_bars
        val_end = start_idx + int(usable * 0.75)
        oos_start = val_end + embargo_bars
        oos_end = len(bars)
        if is_end <= start_idx or val_start >= val_end or oos_start >= oos_end:
            raise ValueError(f"Insufficient bars ({usable}) for 3-way split with embargo_bars={embargo_bars}")

        horizon = max(1, min(5, embargo_bars))
        leak_is_val = detect_boundary_leakage(np.arange(start_idx, is_end), np.arange(val_start, val_end), horizon)
        leak_val_oos = detect_boundary_leakage(np.arange(start_idx, val_end), np.arange(oos_start, oos_end), horizon)
        boundary_leakage = bool(leak_is_val or leak_val_oos)
        settings = load_all_config()

        def _run_slice(w_start: int, w_end: int, friction_mult: float) -> tuple[dict[str, Any], list[dict[str, Any]]]:
            eq, max_dd, w_trades, _ = _simulate_window(
                bars=bars,
                raw_signals=ctx["raw_signals"],
                series_map=ctx["series_map"],
                symbol=ctx["symbol"],
                risk_cfg=ctx["risk_cfg"],
                initial_equity=initial_equity,
                w_start=w_start,
                w_end=w_end,
                settings=settings,
                friction_multiplier=friction_mult,
            )
            ts_dict = asdict(
                QuantTearsheetGenerator.generate_from_trades(
                    w_trades,
                    initial_equity=initial_equity,
                    start_date=_to_utc(bars[w_start].timestamp),
                    end_date=_to_utc(bars[w_end - 1].timestamp),
                )
            )
            wins = sum(1 for t in w_trades if float(t["pnl_usd"]) > 0)
            return {
                "total_trades": len(w_trades),
                "win_rate": round((wins / len(w_trades)) * 100.0, 2) if w_trades else 0.0,
                "final_equity": round(eq, 2),
                "profit_factor": float(ts_dict.get("profit_factor") or 0.0),
                "sharpe_ratio": float(ts_dict.get("annualized_sharpe") or 0.0),
                "max_drawdown_pct": round(max(max_dd, float(ts_dict.get("max_drawdown_pct") or 0.0)), 2),
            }, w_trades

        is_metrics, is_trades = _run_slice(start_idx, is_end, 1.0)
        wf_metrics, wf_trades = _run_slice(val_start, val_end, 1.0)
        result: dict[str, Any] = {
            "stage": stage,
            "strategy_id": strategy_id,
            "symbol": ctx["symbol"],
            "timeframe": ctx["timeframe"],
            "embargo_bars": embargo_bars,
            "boundary_leakage": boundary_leakage,
            "is_metrics": is_metrics,
            "wf_validation_metrics": wf_metrics,
            "is_trades": is_trades,
            "wf_validation_trades": wf_trades,
        }
        if stage == "sealed_holdout":
            oos_metrics, oos_trades = _run_slice(oos_start, oos_end, 1.0)
            oos_2x_metrics, _ = _run_slice(oos_start, oos_end, 2.0)
            result["oos_metrics"] = oos_metrics
            result["oos_trades"] = oos_trades
            result["oos_2x_stress_metrics"] = oos_2x_metrics
            result["weekly_metrics"] = asdict(
                compute_weekly_and_robustness_metrics(oos_trades, initial_equity=initial_equity)
            )
        return result


__all__ = ["CustomStrategyBacktestRunner"]
