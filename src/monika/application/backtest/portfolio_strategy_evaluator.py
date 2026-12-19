"""Chronological event-driven multi-symbol shared-equity portfolio simulator & Two-Stage Holdout."""

from __future__ import annotations

from dataclasses import asdict, dataclass, replace
from datetime import datetime
import math
from types import SimpleNamespace
from typing import Mapping, Optional, Sequence

import numpy as np
import pandas as pd

from monika.application.backtest.custom_strategy_backtester import _round_lots_down, _to_utc
from monika.application.backtest.outcome_evaluator import OutcomeEvaluator
from monika.application.backtest.statistical_tests import (
    detect_boundary_leakage,
    probability_of_backtest_overfitting,
)
from monika.application.backtest.weekly_consistency import compute_weekly_and_robustness_metrics
from monika.domain.execution.market_friction import MarketFrictionModel, default_friction_for_symbol
from monika.domain.market.instrument_identity import resolve_instrument_identity
from monika.domain.risk.position_sizing import get_instrument_spec


@dataclass(frozen=True)
class PortfolioStrategyInput:
    """Single (strategy, symbol) input stream for portfolio simulation."""

    strategy_id: str
    symbol: str
    timeframe: str
    bars_df: pd.DataFrame
    signals: Sequence[Mapping[str, object]]
    sl_atr_mult: float = 1.6
    tp_atr_mult: float = 3.2
    max_holding_bars: int = 48
    cooldown_bars: int = 1
    risk_per_trade_pct: Optional[float] = None


@dataclass(frozen=True)
class PortfolioRiskConfig:
    """Portfolio-level risk, friction, and circuit-breaker configuration."""

    initial_equity: float = 10000.0
    risk_percent_per_trade: float = 1.0
    max_concurrent_positions: int = 4
    currency_exposure_cap: int = 2
    max_daily_drawdown_percent: float = 4.0
    max_weekly_drawdown_percent: float = 8.0
    min_rr_ratio: float = 1.2
    max_rt_cost_ratio: float = 0.20
    friction_multiplier: float = 1.0
    enforce_rollover_deadzone: bool = True
    enforce_friday_close: bool = True


@dataclass
class _OpenSlot:
    exit_ts: datetime
    exit_idx: int
    key: tuple[str, str]
    legs: tuple[tuple[str, str], ...]
    trade: dict[str, object]


def _compute_atr14(df: pd.DataFrame) -> list[float]:
    if df.empty:
        return []
    highs = df["high"].to_numpy(dtype=np.float64, copy=False)
    lows = df["low"].to_numpy(dtype=np.float64, copy=False)
    closes = df["close"].to_numpy(dtype=np.float64, copy=False)
    n = len(closes)
    tr = np.empty(n, dtype=np.float64)
    tr[0] = highs[0] - lows[0]
    if n > 1:
        prev_c = closes[:-1]
        hl = highs[1:] - lows[1:]
        hc = np.abs(highs[1:] - prev_c)
        lc = np.abs(lows[1:] - prev_c)
        tr[1:] = np.maximum(np.maximum(hl, hc), lc)
    csum = np.empty(n + 1, dtype=np.float64)
    csum[0] = 0.0
    np.cumsum(tr, out=csum[1:])
    idx = np.arange(n, dtype=np.int64)
    starts = np.maximum(0, idx - 13)
    counts = (idx - starts + 1).astype(np.float64)
    return ((csum[idx + 1] - csum[starts]) / counts).tolist()


def _is_rollover_deadzone(ts: datetime, is_24_7: bool) -> bool:
    if is_24_7:
        return False
    return (ts.hour == 21 and ts.minute >= 55) or (ts.hour == 22 and ts.minute <= 15)


def _is_friday_close(ts: datetime, is_24_7: bool) -> bool:
    return (not is_24_7) and ts.weekday() == 4 and ts.hour >= 21


def _currency_legs(symbol: str, direction: str) -> tuple[tuple[str, str], ...]:
    ident = resolve_instrument_identity(symbol)
    base = ident.base_currency
    quote = ident.quote_currency
    if base == quote:
        return ((base, "long" if direction == "buy" else "short"),)
    if direction == "buy":
        return ((base, "long"), (quote, "short"))
    return ((base, "short"), (quote, "long"))


def _resolve_sl_tp(
    *,
    direction: str,
    entry_price: float,
    atr_val: float,
    sig: Mapping[str, object],
    sl_atr_mult: float,
    tp_atr_mult: float,
) -> Optional[tuple[float, float]]:
    raw_sl = sig.get("stop_loss")
    raw_tp = sig.get("take_profit")
    if isinstance(raw_sl, (int, float)) and isinstance(raw_tp, (int, float)):
        sl_f, tp_f = float(raw_sl), float(raw_tp)
        if direction == "buy" and sl_f < entry_price < tp_f:
            return sl_f, tp_f
        if direction == "sell" and tp_f < entry_price < sl_f:
            return sl_f, tp_f
    sl_dist = atr_val * sl_atr_mult
    tp_dist = atr_val * tp_atr_mult
    if not math.isfinite(sl_dist) or not math.isfinite(tp_dist) or sl_dist <= 0.0 or tp_dist <= 0.0:
        return None
    if direction == "buy":
        return entry_price - sl_dist, entry_price + tp_dist
    return entry_price + sl_dist, entry_price - tp_dist


def _simulate_position(
    *,
    evaluator: OutcomeEvaluator,
    bars: list[SimpleNamespace],
    entry_idx: int,
    symbol: str,
    strategy_id: str,
    direction: str,
    entry_price: float,
    stop_loss: float,
    take_profit: float,
    executed_lots: float,
    entry_equity: float,
    max_holding_bars: int,
    atr_val: float,
    enforce_friday_close: bool,
) -> tuple[int, dict[str, object]]:
    spec = get_instrument_spec(symbol)
    pip_size = float(getattr(spec, "pip_size", 0.0001) or 0.0001)
    sym_prof = default_friction_for_symbol(symbol, evaluator.friction_profile)
    spread_px = float(sym_prof.get("spread_pips", 1.5)) * evaluator.friction_multiplier * pip_size
    atr_pips = atr_val / pip_size if pip_size > 0.0 else None
    entry_ts = _to_utc(bars[entry_idx].timestamp)
    is_24_7 = resolve_instrument_identity(symbol).is_24_7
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
    outcome: Optional[dict[str, object]] = None
    exit_idx = last_idx
    is_buy = direction == "buy"

    for k in range(entry_idx, last_idx + 1):
        bar = bars[k]
        bar_ts = _to_utc(bar.timestamp)
        if is_buy:
            sl_hit, tp_hit = float(bar.low) <= stop_loss, float(bar.high) >= take_profit
        else:
            sl_hit, tp_hit = float(bar.high) + spread_px >= stop_loss, float(bar.low) + spread_px <= take_profit
        exit_spec: Optional[tuple[str, float, Optional[float]]] = None
        if sl_hit:
            exit_spec = ("sl_hit", stop_loss, stop_loss)
        elif tp_hit:
            exit_spec = ("tp_hit", take_profit, None)
        elif enforce_friday_close and _is_friday_close(bar_ts, is_24_7):
            exit_spec = ("friday_close", float(bar.close), None)
        if exit_spec is not None:
            reason, ex_px, cur_sl = exit_spec
            outcome = evaluator._calculate_outcome(
                trade_obj, bar_ts, ex_px, reason, bar=bar, atr_pips=atr_pips, current_sl=cur_sl
            )
            exit_idx = k
            break

    if outcome is None:
        end_bar = bars[last_idx]
        outcome = evaluator._calculate_outcome(
            trade_obj, _to_utc(end_bar.timestamp), float(end_bar.close), "timeout", bar=end_bar, atr_pips=atr_pips
        )

    pnl_usd = float(str(outcome["pnl_usd"]))
    ret_pct = pnl_usd / entry_equity
    return exit_idx, {
        "strategy_id": strategy_id,
        "symbol": symbol,
        "direction": direction,
        "entry_time": entry_ts,
        "exit_time": _to_utc(outcome["exit_time"]),
        "entry_price": round(entry_price, 5),
        "exit_price": round(float(str(outcome["exit_price"])), 5),
        "stop_loss": round(stop_loss, 5),
        "take_profit": round(take_profit, 5),
        "exit_reason": str(outcome["exit_reason"]),
        "pnl_usd": pnl_usd,
        "pnl_pips": float(str(outcome["pnl_pips"])),
        "entry_equity": float(entry_equity),
        "ret_pct": float(ret_pct),
        "executed_lots": float(executed_lots),
    }


def simulate_portfolio(
    inputs: Sequence[PortfolioStrategyInput],
    *,
    risk_cfg: Optional[PortfolioRiskConfig] = None,
    settings: Optional[dict[str, object]] = None,
) -> dict[str, object]:
    """Run chronological event-driven shared-equity multi-symbol portfolio simulation."""
    cfg = risk_cfg or PortfolioRiskConfig()
    evaluator = OutcomeEvaluator(
        settings=dict(settings or {}),
        apply_costs=True,
        friction_multiplier=cfg.friction_multiplier,
    )

    prepared: list[tuple[PortfolioStrategyInput, list[SimpleNamespace], list[float]]] = []
    events: list[tuple[datetime, int, int, int, Mapping[str, object]]] = []

    for inp_idx, inp in enumerate(inputs):
        df = inp.bars_df
        if df.empty:
            prepared.append((inp, [], []))
            continue
        opens_arr = df["open"].to_numpy(dtype=float)
        highs_arr = df["high"].to_numpy(dtype=float)
        lows_arr = df["low"].to_numpy(dtype=float)
        closes_arr = df["close"].to_numpy(dtype=float)
        vols_arr = df["volume"].to_numpy(dtype=float) if "volume" in df.columns else np.zeros(len(df), dtype=float)
        bars = [
            SimpleNamespace(
                timestamp=_to_utc(ts),
                open=float(o),
                high=float(h),
                low=float(lo),
                close=float(c),
                volume=float(v),
            )
            for ts, o, h, lo, c, v in zip(df.index, opens_arr, highs_arr, lows_arr, closes_arr, vols_arr)
        ]
        atr14 = _compute_atr14(df)
        prepared.append((inp, bars, atr14))
        for sig in inp.signals:
            sig_idx = int(str(sig["bar_index"]))
            entry_idx = sig_idx + 1
            if 0 <= sig_idx < len(bars) and entry_idx < len(bars):
                events.append((_to_utc(bars[entry_idx].timestamp), inp_idx, sig_idx, entry_idx, sig))

    events.sort(key=lambda item: (item[0], item[1], item[3]))

    equity = peak_equity = float(cfg.initial_equity)
    max_dd_pct = 0.0
    day_key: Optional[tuple[int, int, int]] = None
    week_key: Optional[tuple[int, int]] = None
    day_start_eq = week_start_eq = equity
    open_slots: list[_OpenSlot] = []
    last_exit_idx: dict[tuple[str, str], int] = {}
    closed_trades: list[dict[str, object]] = []
    rejected_counts: dict[str, int] = {}

    def _reject(reason: str) -> None:
        rejected_counts[reason] = rejected_counts.get(reason, 0) + 1

    def _settle_until(cutoff_ts: Optional[datetime]) -> None:
        nonlocal equity, peak_equity, max_dd_pct
        to_close = sorted(
            (s for s in open_slots if cutoff_ts is None or s.exit_ts <= cutoff_ts), key=lambda s: s.exit_ts
        )
        open_slots[:] = [s for s in open_slots if cutoff_ts is not None and s.exit_ts > cutoff_ts]
        for slot in to_close:
            last_exit_idx[slot.key] = max(last_exit_idx.get(slot.key, -1), slot.exit_idx)
            equity = max(0.0, equity + float(str(slot.trade["pnl_usd"])))
            peak_equity = max(peak_equity, equity)
            max_dd_pct = max(max_dd_pct, ((peak_equity - equity) / peak_equity) * 100.0)
            closed_trades.append(slot.trade)

    for entry_ts, inp_idx, sig_idx, entry_idx, sig in events:
        _settle_until(entry_ts)
        if equity <= 0.0:
            break

        cur_day = (entry_ts.year, entry_ts.month, entry_ts.day)
        if day_key != cur_day:
            day_key = cur_day
            day_start_eq = equity
        iso = entry_ts.isocalendar()
        cur_week = (iso[0], iso[1])
        if week_key != cur_week:
            week_key = cur_week
            week_start_eq = equity

        inp, bars, atr14 = prepared[inp_idx]
        symbol = inp.symbol.upper()
        key = (inp.strategy_id, symbol)
        is_24_7 = resolve_instrument_identity(symbol).is_24_7

        reject_reason: Optional[str] = None
        if cfg.enforce_rollover_deadzone and _is_rollover_deadzone(entry_ts, is_24_7):
            reject_reason = "rollover_deadzone"
        elif cfg.enforce_friday_close and _is_friday_close(entry_ts, is_24_7):
            reject_reason = "friday_close"
        elif any(s.key == key for s in open_slots):
            reject_reason = "duplicate_open_slot"
        elif entry_idx <= last_exit_idx.get(key, -1) + inp.cooldown_bars:
            reject_reason = "cooldown"
        elif len(open_slots) >= cfg.max_concurrent_positions:
            reject_reason = "max_concurrent_positions"
        elif day_start_eq > 0.0 and ((day_start_eq - equity) / day_start_eq) * 100.0 >= cfg.max_daily_drawdown_percent:
            reject_reason = "daily_drawdown_breaker"
        elif (
            week_start_eq > 0.0
            and ((week_start_eq - equity) / week_start_eq) * 100.0 >= cfg.max_weekly_drawdown_percent
        ):
            reject_reason = "weekly_drawdown_breaker"
        if reject_reason is not None:
            _reject(reject_reason)
            continue

        entry_px = float(bars[entry_idx].open)
        if not math.isfinite(entry_px) or entry_px <= 0.0:
            _reject("invalid_entry_price")
            continue

        direction = str(sig["direction"]).lower()
        sl_tp = _resolve_sl_tp(
            direction=direction,
            entry_price=entry_px,
            atr_val=atr14[sig_idx],
            sig=sig,
            sl_atr_mult=inp.sl_atr_mult,
            tp_atr_mult=inp.tp_atr_mult,
        )
        if sl_tp is None:
            _reject("invalid_sl_tp")
            continue
        sl_px, tp_px = sl_tp
        sl_dist = abs(entry_px - sl_px)
        tp_dist = abs(tp_px - entry_px)
        if (tp_dist / sl_dist) < (cfg.min_rr_ratio - 1e-9):
            _reject("min_rr_ratio")
            continue

        spec = get_instrument_spec(symbol)
        pip_size = float(getattr(spec, "pip_size", 0.0001) or 0.0001)
        sym_prof = default_friction_for_symbol(symbol, evaluator.friction_profile)
        rt_cost_px = (
            (float(sym_prof.get("spread_pips", 1.5)) + 2.0 * float(sym_prof.get("slippage_pips", 0.5)))
            * cfg.friction_multiplier
            * pip_size
        )
        if (rt_cost_px / sl_dist) > cfg.max_rt_cost_ratio:
            _reject("max_rt_cost_ratio")
            continue

        legs = _currency_legs(symbol, direction)
        leg_counts: dict[tuple[str, str], int] = {}
        for slot in open_slots:
            for lg in slot.legs:
                leg_counts[lg] = leg_counts.get(lg, 0) + 1
        if any(leg_counts.get(lg, 0) + 1 > cfg.currency_exposure_cap for lg in legs):
            _reject("currency_exposure_cap")
            continue

        contract_size = evaluator.get_contract_size(symbol)
        sl_pips = sl_dist / pip_size
        pip_val = MarketFrictionModel.pip_value_per_lot(
            symbol=symbol,
            pip_size=pip_size,
            contract_size=contract_size,
            exit_price=entry_px,
            spec_pip_value=getattr(spec, "pip_value_per_lot", None),
        )
        risk_pct = (
            inp.risk_per_trade_pct if inp.risk_per_trade_pct is not None else cfg.risk_percent_per_trade
        ) / 100.0
        raw_lots = (equity * risk_pct) / (sl_pips * pip_val) if (sl_pips > 0.0 and pip_val > 0.0) else 0.0
        lots = _round_lots_down(raw_lots, symbol)
        if lots <= 0.0:
            _reject("lot_below_min")
            continue

        exit_idx, trade = _simulate_position(
            evaluator=evaluator,
            bars=bars,
            entry_idx=entry_idx,
            symbol=symbol,
            strategy_id=inp.strategy_id,
            direction=direction,
            entry_price=entry_px,
            stop_loss=sl_px,
            take_profit=tp_px,
            executed_lots=lots,
            entry_equity=equity,
            max_holding_bars=inp.max_holding_bars,
            atr_val=atr14[sig_idx],
            enforce_friday_close=cfg.enforce_friday_close,
        )
        open_slots.append(
            _OpenSlot(exit_ts=_to_utc(trade["exit_time"]), exit_idx=exit_idx, key=key, legs=legs, trade=trade)
        )

    _settle_until(None)
    wins = sum(1 for t in closed_trades if float(str(t["pnl_usd"])) > 0.0)
    gross_win = sum(float(str(t["pnl_usd"])) for t in closed_trades if float(str(t["pnl_usd"])) > 0.0)
    gross_loss = sum(abs(float(str(t["pnl_usd"]))) for t in closed_trades if float(str(t["pnl_usd"])) < 0.0)
    pf = (gross_win / gross_loss) if gross_loss > 1e-12 else (float("inf") if gross_win > 0.0 else 0.0)

    return {
        "initial_equity": round(cfg.initial_equity, 2),
        "final_equity": round(equity, 2),
        "net_return_pct": round(((equity - cfg.initial_equity) / cfg.initial_equity) * 100.0, 2)
        if cfg.initial_equity > 0.0
        else 0.0,
        "total_trades": len(closed_trades),
        "win_rate": round((wins / len(closed_trades)) * 100.0, 2) if closed_trades else 0.0,
        "profit_factor": round(pf, 3) if math.isfinite(pf) else pf,
        "max_drawdown_pct": round(max_dd_pct, 2),
        "trades": closed_trades,
        "rejected_counts": rejected_counts,
    }


def _slice_inputs(
    inputs: Sequence[PortfolioStrategyInput],
    *,
    embargo_bars: int,
    window: str,
) -> tuple[list[PortfolioStrategyInput], bool]:
    sliced: list[PortfolioStrategyInput] = []
    leakage = False
    horizon = max(1, min(5, embargo_bars))
    for inp in inputs:
        n = len(inp.bars_df)
        is_end = int(n * 0.50)
        val_start = is_end + embargo_bars
        val_end = int(n * 0.75)
        oos_start = val_end + embargo_bars
        if is_end <= 0 or val_start >= val_end or oos_start >= n:
            raise ValueError(f"Insufficient bars ({n}) in {inp.symbol} for 3-way split with embargo={embargo_bars}")

        if detect_boundary_leakage(
            np.arange(0, is_end), np.arange(val_start, val_end), horizon
        ) or detect_boundary_leakage(np.arange(0, val_end), np.arange(oos_start, n), horizon):
            leakage = True

        w_start, w_end = (
            (0, is_end) if window == "is" else ((val_start, val_end) if window == "val" else (oos_start, n))
        )
        sub_df = inp.bars_df.iloc[w_start:w_end].copy()
        sub_sigs = [
            {**sig, "bar_index": int(str(sig["bar_index"])) - w_start}
            for sig in inp.signals
            if w_start <= int(str(sig["bar_index"])) < w_end - 1
        ]
        sliced.append(replace(inp, bars_df=sub_df, signals=sub_sigs))
    return sliced, leakage


def evaluate_portfolio_stage1_explore(
    inputs: Sequence[PortfolioStrategyInput],
    *,
    risk_cfg: Optional[PortfolioRiskConfig] = None,
    embargo_bars: int = 24,
    settings: Optional[dict[str, object]] = None,
) -> dict[str, object]:
    """Stage 1 Explore: evaluates ONLY IS (50%) and WF Validation (25%); holdout is physically excluded."""
    if embargo_bars < 0:
        raise ValueError(f"embargo_bars must be >= 0 (got {embargo_bars})")
    is_inputs, leak_is = _slice_inputs(inputs, embargo_bars=embargo_bars, window="is")
    val_inputs, leak_val = _slice_inputs(inputs, embargo_bars=embargo_bars, window="val")
    return {
        "stage": "explore",
        "embargo_bars": embargo_bars,
        "boundary_leakage": bool(leak_is or leak_val),
        "is_result": simulate_portfolio(is_inputs, risk_cfg=risk_cfg, settings=settings),
        "val_result": simulate_portfolio(val_inputs, risk_cfg=risk_cfg, settings=settings),
    }


def audit_portfolio_sealed_holdout(
    inputs: Sequence[PortfolioStrategyInput],
    *,
    risk_cfg: Optional[PortfolioRiskConfig] = None,
    embargo_bars: int = 24,
    settings: Optional[dict[str, object]] = None,
    plateau_variants: bool = True,
) -> dict[str, object]:
    """Stage 2 Sealed Holdout: unlocks Locked OOS (25%), 2x friction stress, PBO plateau, & weekly metrics."""
    if embargo_bars < 0:
        raise ValueError(f"embargo_bars must be >= 0 (got {embargo_bars})")
    cfg = risk_cfg or PortfolioRiskConfig()
    oos_inputs, leakage = _slice_inputs(inputs, embargo_bars=embargo_bars, window="oos")
    oos_res = simulate_portfolio(oos_inputs, risk_cfg=cfg, settings=settings)
    oos_2x_res = simulate_portfolio(oos_inputs, risk_cfg=replace(cfg, friction_multiplier=2.0), settings=settings)
    oos_trades_obj = oos_res["trades"]
    oos_trades = oos_trades_obj if isinstance(oos_trades_obj, list) else []
    weekly_metrics = asdict(compute_weekly_and_robustness_metrics(oos_trades, initial_equity=cfg.initial_equity))

    cscv_pbo: dict[str, object] = {"status": "skipped", "pbo": None, "is_overfit": None, "n_combinations": 0}
    if plateau_variants:
        variant_returns: list[list[float]] = []
        for mult in (0.9, 1.0, 1.1):
            var_inputs = [
                replace(inp, sl_atr_mult=inp.sl_atr_mult * mult, tp_atr_mult=inp.tp_atr_mult * mult)
                for inp in oos_inputs
            ]
            var_trades_obj = simulate_portfolio(var_inputs, risk_cfg=cfg, settings=settings)["trades"]
            var_trades = var_trades_obj if isinstance(var_trades_obj, list) else []
            variant_returns.append([float(str(t["ret_pct"])) for t in var_trades])
        min_len = min((len(r) for r in variant_returns), default=0)
        if min_len >= 8:
            mat = np.column_stack([np.asarray(r[:min_len], dtype=np.float64) for r in variant_returns])
            cscv_pbo = probability_of_backtest_overfitting(mat, n_partitions=min(8, max(4, (min_len // 2) * 2)))
        else:
            cscv_pbo = {"status": "insufficient_trades", "pbo": None, "is_overfit": None, "n_combinations": 0}

    return {
        "stage": "sealed_holdout",
        "embargo_bars": embargo_bars,
        "boundary_leakage": leakage,
        "oos_result": oos_res,
        "oos_2x_stress_result": oos_2x_res,
        "weekly_metrics": weekly_metrics,
        "cscv_pbo": cscv_pbo,
    }


__all__ = [
    "PortfolioRiskConfig",
    "PortfolioStrategyInput",
    "audit_portfolio_sealed_holdout",
    "evaluate_portfolio_stage1_explore",
    "simulate_portfolio",
]
