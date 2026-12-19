"""Scale-invariant weekly consistency, bootstrap, jackknife, and multiplicative Monte Carlo analytics."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import math
from typing import Mapping, Sequence

import numpy as np

from monika.application.backtest.statistical_tests import compute_sample_moments


@dataclass(frozen=True)
class WeeklyConsistencyMetrics:
    """Scale-invariant weekly consistency and robustness metrics."""

    insufficient_sample: bool = False
    n_trades: int = 0
    total_weeks: int = 0
    active_weeks: int = 0
    avg_trades_per_week: float = 0.0
    min_trades_per_week: int = 0
    profitable_weeks: int = 0
    profitable_weeks_pct: float = 0.0
    weekly_profit_factor: float = 0.0
    worst_week_pnl_pct: float = 0.0
    best_week_pnl_pct: float = 0.0
    median_week_pnl_pct: float = 0.0
    max_consecutive_losing_weeks: int = 0
    profit_factor: float = 0.0
    pf_lcb_95: float = 0.0
    weekly_t_stat: float = 0.0
    weekly_p_value: float = 1.0
    trimmed_profit_factor: float = 0.0
    trimmed_net_return_pct: float = 0.0
    mc_var95_dd: float = 0.0
    mc_var99_dd: float = 0.0
    risk_of_ruin_prob: float = 0.0
    first_half_pf: float = 0.0
    second_half_pf: float = 0.0
    n_symbols: int = 0
    max_single_symbol_share: float = 0.0
    other_symbols_net_negative: bool = False
    per_trade_sr: float = 0.0
    skew: float = 0.0
    excess_kurt: float = 0.0


def _get_field(trade: object, key: str, default: object = None) -> object:
    if isinstance(trade, Mapping):
        return trade.get(key, default)
    return getattr(trade, key, default)


def _parse_utc_datetime(val: object) -> datetime | None:
    if isinstance(val, datetime):
        return val.replace(tzinfo=timezone.utc) if val.tzinfo is None else val.astimezone(timezone.utc)
    if val is None:
        return None
    try:
        s = str(val).strip()
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        dt = datetime.fromisoformat(s)
        return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)
    except ValueError, TypeError:
        return None


def _to_finite_float(val: object) -> float | None:
    if val is None or isinstance(val, bool) or not isinstance(val, (int, float, str)):
        return None
    try:
        f = float(val)
    except ValueError, TypeError:
        return None
    return f if math.isfinite(f) else None


def _profit_factor_from_returns(rets: Sequence[float] | np.ndarray) -> float:
    pos = 0.0
    neg = 0.0
    for r in rets:
        rf = float(r)
        if rf > 0.0:
            pos += rf
        elif rf < 0.0:
            neg += abs(rf)
    if neg > 1e-12:
        return pos / neg
    return float("inf") if pos > 0.0 else 0.0


def _one_sided_p_value(t_stat: float) -> float:
    if not math.isfinite(t_stat):
        return 1.0
    return float(0.5 * math.erfc(t_stat / math.sqrt(2.0)))


def _max_losing_streak(weekly_rets: Sequence[float]) -> int:
    best = 0
    cur = 0
    for w in weekly_rets:
        if w < 0.0:
            cur += 1
            if cur > best:
                best = cur
        else:
            cur = 0
    return best


def compute_weekly_and_robustness_metrics(
    trades: Sequence[object],
    *,
    initial_equity: float = 10000.0,
    seed: int = 42,
    bootstrap_iters: int = 2000,
    mc_iters: int = 1000,
    ruin_dd_pct: float = 20.0,
) -> WeeklyConsistencyMetrics:
    """Compute scale-invariant weekly consistency and robustness analytics."""
    if not trades or not math.isfinite(initial_equity) or initial_equity <= 0.0:
        return WeeklyConsistencyMetrics(insufficient_sample=True)

    parsed: list[tuple[datetime, float, str]] = []
    running_eq = float(initial_equity)

    for tr in trades:
        dt = _parse_utc_datetime(_get_field(tr, "exit_time"))
        if dt is None:
            return WeeklyConsistencyMetrics(insufficient_sample=True)

        sym_raw = _get_field(tr, "symbol", "UNKNOWN")
        symbol = str(sym_raw).strip() if sym_raw else "UNKNOWN"

        ret_explicit = _to_finite_float(_get_field(tr, "ret_pct"))
        pnl_usd = _to_finite_float(_get_field(tr, "pnl_usd"))
        entry_eq = _to_finite_float(_get_field(tr, "entry_equity"))

        if ret_explicit is not None:
            r_i = ret_explicit
            running_eq = max(1e-9, running_eq * (1.0 + r_i))
        else:
            if pnl_usd is None:
                return WeeklyConsistencyMetrics(insufficient_sample=True)
            denom = entry_eq if entry_eq is not None else running_eq
            if denom <= 0.0:
                return WeeklyConsistencyMetrics(insufficient_sample=True)
            r_i = pnl_usd / denom
            running_eq = max(1e-9, running_eq + pnl_usd)

        parsed.append((dt, r_i, symbol))

    parsed.sort(key=lambda item: item[0])
    returns = [item[1] for item in parsed]
    n_trades = len(returns)

    # ISO-week compounded returns with inactive calendar weeks padded to 0.0
    week_buckets: dict[tuple[int, int], list[float]] = {}
    for dt, r_i, _ in parsed:
        iso = dt.isocalendar()
        week_buckets.setdefault((iso[0], iso[1]), []).append(r_i)

    min_date = parsed[0][0].date()
    max_date = parsed[-1][0].date()
    cur_monday = min_date - timedelta(days=min_date.weekday())
    end_monday = max_date - timedelta(days=max_date.weekday())

    weekly_returns: list[float] = []
    week_counts: list[int] = []
    while cur_monday <= end_monday:
        iso = cur_monday.isocalendar()
        key = (iso[0], iso[1])
        rets_in_week = week_buckets.get(key, [])
        week_counts.append(len(rets_in_week))
        if rets_in_week:
            compounded = 1.0
            for r_w in rets_in_week:
                compounded *= 1.0 + r_w
            weekly_returns.append(compounded - 1.0)
        else:
            weekly_returns.append(0.0)
        cur_monday += timedelta(days=7)

    total_weeks = len(weekly_returns)
    active_weeks = sum(1 for c in week_counts if c > 0)
    profitable_weeks = sum(1 for w in weekly_returns if w > 0.0)
    weekly_arr = np.asarray(weekly_returns, dtype=float)

    # Weekly Block Bootstrap & Multiplicative MC (Rust fast-path when available)
    from monika.core.native.rust_bridge import weekly_bootstrap_and_mc_f64

    returns_arr = np.asarray(returns, dtype=float)
    rust_wb = weekly_bootstrap_and_mc_f64(
        weekly_arr,
        returns_arr,
        bootstrap_iters=max(1, bootstrap_iters),
        mc_iters=max(1, mc_iters),
        ruin_dd_pct=ruin_dd_pct,
        seed=seed,
    )
    mc_var95_dd = 0.0
    mc_var99_dd = 0.0
    risk_of_ruin_prob = 0.0
    if rust_wb is not None:
        pf_lcb_95 = rust_wb["pf_lcb_95"]
        mc_var95_dd = rust_wb["mc_var95_dd"]
        mc_var99_dd = rust_wb["mc_var99_dd"]
        risk_of_ruin_prob = rust_wb["risk_of_ruin_prob"]
    else:
        rng = np.random.default_rng(seed)
        boot_pfs = np.empty(max(1, bootstrap_iters), dtype=float)
        for b_idx in range(max(1, bootstrap_iters)):
            sample = rng.choice(weekly_arr, size=total_weeks, replace=True)
            boot_pfs[b_idx] = _profit_factor_from_returns(sample)
        pf_lcb_95 = float(np.percentile(boot_pfs, 5.0, method="lower"))

    if total_weeks >= 2:
        w_mean = float(np.mean(weekly_arr))
        w_std = float(np.std(weekly_arr, ddof=1))
        if w_std > 1e-12:
            weekly_t_stat = w_mean / (w_std / math.sqrt(total_weeks))
            weekly_p_value = _one_sided_p_value(weekly_t_stat)
        else:
            weekly_t_stat = 0.0
            weekly_p_value = 1.0
    else:
        weekly_t_stat = 0.0
        weekly_p_value = 1.0

    # Jackknife Top-5% Outlier Trimming
    if n_trades > 1:
        k_trim = min(n_trades - 1, max(1, math.ceil(0.05 * n_trades)))
        sorted_rets = sorted(returns)
        trimmed = sorted_rets[: n_trades - k_trim]
    else:
        trimmed = list(returns)
    trimmed_pf = _profit_factor_from_returns(trimmed)
    trimmed_net_ret_pct = (float(np.prod(1.0 + np.asarray(trimmed, dtype=float))) - 1.0) * 100.0

    # Multiplicative Percentage-Return Monte Carlo (fallback when Rust disabled)
    if rust_wb is None:
        rng = np.random.default_rng(seed + 1)
        n_mc = max(1, mc_iters)
        max_dds = np.empty(n_mc, dtype=float)
        for m_idx in range(n_mc):
            perm = rng.permutation(returns_arr)
            curve = np.cumprod(np.maximum(0.01, 1.0 + perm))
            peaks = np.maximum(1.0, np.maximum.accumulate(curve))
            dds_pct = ((peaks - curve) / peaks) * 100.0
            max_dds[m_idx] = float(np.max(dds_pct))

        mc_var95_dd = float(np.percentile(max_dds, 95.0))
        mc_var99_dd = float(np.percentile(max_dds, 99.0))
        risk_of_ruin_prob = float(np.mean(max_dds >= ruin_dd_pct))

    # Regime split
    mid = n_trades // 2
    first_half_pf = _profit_factor_from_returns(returns[:mid]) if mid > 0 else 0.0
    second_half_pf = _profit_factor_from_returns(returns[mid:]) if n_trades - mid > 0 else 0.0

    # Portfolio concentration
    sym_totals: dict[str, float] = {}
    for _, r_i, sym in parsed:
        sym_totals[sym] = sym_totals.get(sym, 0.0) + r_i
    n_symbols = len(sym_totals)
    pos_sym_sum = sum(v for v in sym_totals.values() if v > 0.0)
    top_sym, top_val = max(sym_totals.items(), key=lambda kv: kv[1])
    max_single_symbol_share = max(0.0, min(1.0, top_val / pos_sym_sum)) if pos_sym_sum > 1e-12 else 0.0
    other_sum = sum(v for k, v in sym_totals.items() if k != top_sym)
    other_symbols_net_negative = n_symbols > 1 and other_sum < 0.0

    # Per-trade moments
    mean_r, std_r, skew, excess_kurt = compute_sample_moments(returns)
    per_trade_sr = (mean_r / std_r) if std_r > 1e-12 else 0.0

    return WeeklyConsistencyMetrics(
        insufficient_sample=False,
        n_trades=n_trades,
        total_weeks=total_weeks,
        active_weeks=active_weeks,
        avg_trades_per_week=n_trades / total_weeks,
        min_trades_per_week=min(week_counts),
        profitable_weeks=profitable_weeks,
        profitable_weeks_pct=(profitable_weeks / total_weeks) * 100.0,
        weekly_profit_factor=_profit_factor_from_returns(weekly_returns),
        worst_week_pnl_pct=float(np.min(weekly_arr)) * 100.0,
        best_week_pnl_pct=float(np.max(weekly_arr)) * 100.0,
        median_week_pnl_pct=float(np.median(weekly_arr)) * 100.0,
        max_consecutive_losing_weeks=_max_losing_streak(weekly_returns),
        profit_factor=_profit_factor_from_returns(returns),
        pf_lcb_95=pf_lcb_95,
        weekly_t_stat=weekly_t_stat,
        weekly_p_value=weekly_p_value,
        trimmed_profit_factor=trimmed_pf,
        trimmed_net_return_pct=trimmed_net_ret_pct,
        mc_var95_dd=mc_var95_dd,
        mc_var99_dd=mc_var99_dd,
        risk_of_ruin_prob=risk_of_ruin_prob,
        first_half_pf=first_half_pf,
        second_half_pf=second_half_pf,
        n_symbols=n_symbols,
        max_single_symbol_share=max_single_symbol_share,
        other_symbols_net_negative=other_symbols_net_negative,
        per_trade_sr=per_trade_sr,
        skew=skew,
        excess_kurt=excess_kurt,
    )
