"""
Comprehensive Backtest Report Generator with Daily-Resampled Sharpe & Sortino Ratios.
"""

import logging
import math
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

import numpy as np

logger = logging.getLogger("TradingAgent.ReportGenerator")


class ReportGenerator:
    def __init__(
        self,
        run: Any,
        trades: List[Any],
        equity_curve: Optional[List[Dict[str, Any]]] = None,
        start_date: Optional[datetime] = None,
        end_date: Optional[datetime] = None,
        benchmark_returns: Optional[List[float]] = None,
        benchmark_symbol: str = "BENCHMARK",
    ):
        self.run = run
        self.trades = trades or []
        self.equity_curve = equity_curve or []
        self.start_date = start_date or getattr(run, "start_date", None)
        self.end_date = end_date or getattr(run, "end_date", None)
        self.benchmark_returns = benchmark_returns
        self.benchmark_symbol = benchmark_symbol
        self.benchmark_metrics: Optional[Dict[str, Any]] = None
        self.wilson_lower = 0.0
        self.wilson_upper = 0.0
        self.expectancy_r = 0.0
        self.sortino_ratio = 0.0
        self.calmar_ratio = 0.0
        self.omega_ratio = 0.0
        self.cvar_95 = 0.0
        self.ulcer_index = 0.0

    def calculate_metrics(self):
        """Calculates institutional backtesting performance metrics."""
        initial_eq = getattr(self.run, "initial_equity", 10000.0) or 10000.0
        if not self.trades:
            self.run.total_trades = 0
            self.run.win_rate = 0.0
            self.run.profit_factor = 0.0
            self.run.sharpe_ratio = 0.0
            self.run.max_drawdown_pct = 0.0
            self.run.final_equity = initial_eq
            self.calmar_ratio = 0.0
            self.omega_ratio = 0.0
            self.cvar_95 = 0.0
            self.ulcer_index = 0.0
            return

        self.run.total_trades = len(self.trades)

        wins = [t for t in self.trades if (t.pnl_pct or 0) > 0]
        losses = [t for t in self.trades if (t.pnl_pct or 0) <= 0]

        self.run.win_rate = round((len(wins) / len(self.trades)) * 100, 2)

        def _get_trade_usd(t):
            if hasattr(t, "pnl_usd") and getattr(t, "pnl_usd", None) is not None:
                return float(t.pnl_usd)
            if hasattr(t, "pnl") and getattr(t, "pnl", None) is not None:
                return float(t.pnl)
            eq_pct = getattr(t, "pnl_equity_pct", None)
            if eq_pct is not None:
                return (float(eq_pct) / 100.0) * initial_eq
            pnl_pct = getattr(t, "pnl_pct", None)
            return (float(pnl_pct or 0.0) / 100.0) * initial_eq

        curve_pnls = [
            float(item["trade_pnl_usd"])
            for item in (self.equity_curve or [])
            if isinstance(item, dict) and item.get("trade_pnl_usd") is not None
        ]
        trade_pnls = curve_pnls if len(curve_pnls) == len(self.trades) else [_get_trade_usd(t) for t in self.trades]
        gross_profit = sum(p for p in trade_pnls if p > 0)
        gross_loss = abs(sum(p for p in trade_pnls if p < 0))

        self.run.profit_factor = (
            round(gross_profit / gross_loss, 2) if gross_loss > 0 else (99.0 if gross_profit > 0 else 0.0)
        )

        # 0. Synthesize equity curve if missing from trade sequence
        if (not self.equity_curve or not isinstance(self.equity_curve, list)) and self.trades:
            cur_eq = initial_eq
            first_ts = self.start_date or getattr(self.trades[0], "entry_time", datetime.now(timezone.utc))
            synth_curve = [{"timestamp": first_ts, "equity": initial_eq}]
            for t in sorted(
                self.trades,
                key=lambda tr: (
                    getattr(tr, "exit_time", None)
                    or getattr(tr, "entry_time", None)
                    or datetime.min.replace(tzinfo=timezone.utc)
                ),
            ):
                pnl = getattr(t, "pnl_usd", None)
                if pnl is None:
                    pnl = (float(getattr(t, "pnl_pct", 0.0) or 0.0) / 100.0) * initial_eq
                cur_eq += float(pnl)
                ts = getattr(t, "exit_time", None) or getattr(t, "entry_time", None)
                synth_curve.append({"timestamp": ts, "equity": cur_eq})
            self.equity_curve = synth_curve

        # 1. Resample equity curve to Daily Return Series
        daily_returns = self._resample_daily_returns(initial_eq)

        # Determine annualization factor: asset-weighted based on crypto fraction (252 for FX, 365 for Crypto)
        crypto_symbols = ("BTC", "ETH", "SOL", "XRP", "BNB")
        total_t_count = len(self.trades)
        crypto_t_count = sum(1 for t in self.trades if any(c in t.symbol.upper() for c in crypto_symbols))

        has_crypto = crypto_t_count > 0
        crypto_fraction = (crypto_t_count / total_t_count) if total_t_count > 0 else 0.0
        ann_factor = round(252.0 + (crypto_fraction * (365.0 - 252.0)), 2)

        # 2. Annualized Daily Sharpe Ratio
        if len(daily_returns) > 1:
            mean_ret = float(np.mean(daily_returns))
            std_ret = float(np.std(daily_returns, ddof=1))
            if std_ret > 1e-8:
                self.run.sharpe_ratio = round(float((mean_ret / std_ret) * np.sqrt(ann_factor)), 2)
            else:
                self.run.sharpe_ratio = 0.0

            # 3. Annualized Sortino Ratio (Downside semi-deviation over all N periods)
            downside_sq = [min(0.0, r) ** 2 for r in daily_returns]
            if any(r < 0 for r in daily_returns):
                downside_std = float(np.sqrt(np.mean(downside_sq)))
                if downside_std > 1e-8:
                    self.sortino_ratio = round(float((mean_ret / downside_std) * np.sqrt(ann_factor)), 2)
                else:
                    self.sortino_ratio = 0.0
            else:
                self.sortino_ratio = 99.0 if mean_ret > 0 else 0.0
        else:
            self.run.sharpe_ratio = 0.0
            self.sortino_ratio = 0.0

        # 4. Expectancy per-R (exclude scratch trades from avg loss calculation)
        strict_losses = [t for t in losses if (t.pnl_pct or 0) < 0]
        avg_loss_pct = (
            abs(sum(t.pnl_pct for t in strict_losses if t.pnl_pct) / len(strict_losses)) if strict_losses else 1.0
        )
        avg_win_pct = sum(t.pnl_pct for t in wins if t.pnl_pct) / len(wins) if wins else 0.0
        win_rate_dec = len(wins) / len(self.trades)
        loss_rate_dec = 1.0 - win_rate_dec
        self.expectancy_r = (
            round((win_rate_dec * (avg_win_pct / avg_loss_pct) - loss_rate_dec), 2) if avg_loss_pct > 0 else 0.0
        )

        # 5. Max Drawdown %
        curve_to_use = (
            [p for p in self.equity_curve] if (self.equity_curve and isinstance(self.equity_curve, list)) else []
        )

        if curve_to_use:
            equities = [
                p.get("equity", initial_eq) if isinstance(p, dict) else float(p) for p in curve_to_use if p is not None
            ]
            if equities:
                peak = initial_eq
                max_dd = 0.0
                for eq in equities:
                    if eq > peak:
                        peak = eq
                    dd = (peak - eq) / peak if peak > 0 else 0.0
                    if dd > max_dd:
                        max_dd = dd
                self.run.max_drawdown_pct = round(max_dd * 100.0, 2)
                self.run.final_equity = round(float(equities[-1]), 2)
            else:
                self.run.max_drawdown_pct = 0.0
                self.run.final_equity = initial_eq
        else:
            self.run.max_drawdown_pct = 0.0
            tot_pnl = sum(getattr(t, "pnl", 0.0) or 0.0 for t in self.trades)
            self.run.final_equity = round(float(initial_eq + tot_pnl), 2)

        # 6. Wilson Score 95% Confidence Interval for Win Rate
        tot_trades = self.run.total_trades or 0
        if tot_trades > 0:
            z = 1.96  # 95% CI
            n = float(tot_trades)
            p = float(len(wins)) / n
            denominator = 1.0 + (z**2) / n
            centre_adjusted = p + (z**2) / (2.0 * n)
            adjusted_std = np.sqrt((p * (1.0 - p) + (z**2) / (4.0 * n)) / n)
            self.wilson_lower = max(0.0, float((centre_adjusted - z * adjusted_std) / denominator))
            self.wilson_upper = min(1.0, float((centre_adjusted + z * adjusted_std) / denominator))
        else:
            self.wilson_lower = 0.0
            self.wilson_upper = 0.0

        # 7. Extended Risk Metrics
        if len(daily_returns) > 1:
            var_5 = float(np.percentile(daily_returns, 5))
            tail_losses = [r for r in daily_returns if r <= var_5 and r < 0]
            self.cvar_95 = round(abs(float(np.mean(tail_losses))) * 100.0, 2) if tail_losses else 0.0
        else:
            self.cvar_95 = 0.0

        if len(daily_returns) > 0:
            pos_excess = sum(max(r, 0.0) for r in daily_returns)
            neg_excess = sum(max(-r, 0.0) for r in daily_returns)
            self.omega_ratio = (
                round(float(pos_excess / neg_excess), 2) if neg_excess > 1e-8 else (99.0 if pos_excess > 0 else 0.0)
            )
        else:
            self.omega_ratio = 0.0

        if self.equity_curve:
            equities = [p.get("equity", initial_eq) if isinstance(p, dict) else float(p) for p in self.equity_curve]
            peak = initial_eq
            dd_sq = []
            for eq in equities:
                if eq > peak:
                    peak = eq
                dd_pct = ((peak - eq) / peak) * 100.0 if peak > 0 else 0.0
                dd_sq.append(dd_pct**2)
            self.ulcer_index = round(float(np.sqrt(np.mean(dd_sq))), 2) if dd_sq else 0.0
        else:
            self.ulcer_index = 0.0

        max_dd = float(self.run.max_drawdown_pct or 0.0)
        if max_dd > 0 and len(daily_returns) > 1:
            ann_return = float(np.mean(daily_returns) * ann_factor) * 100.0
            self.calmar_ratio = round(ann_return / max_dd, 2)
        else:
            self.calmar_ratio = 0.0

        # 8. Monte Carlo Permutation Drawdown Analysis
        self.compute_monte_carlo_drawdowns(num_simulations=1000)

        # 9. Benchmark Comparison (auto-compute when benchmark_returns was supplied)
        if self.benchmark_returns:
            self.compute_benchmark_comparison()

    def compute_monte_carlo_drawdowns(self, num_simulations: int = 10000) -> Dict[str, float]:
        """
        Runs Monte Carlo trade permutation to estimate 95% and 99% VaR Max Drawdown.
        """
        from monika.application.backtest.monte_carlo_engine import MonteCarloStressTester

        tester = MonteCarloStressTester(seed=42)
        initial_eq = float(getattr(self.run, "initial_equity", 10000.0) or 10000.0)
        # Use actual fractional equity returns (dollar PnL / initial equity) rather than unleveraged price %
        trade_returns = [
            float(item["trade_pnl_usd"]) / initial_eq
            for item in self.equity_curve
            if isinstance(item, dict) and "trade_pnl_usd" in item and item.get("trade_pnl_usd") is not None
        ]
        if not trade_returns:
            trade_returns = [float(t.pnl_pct or 0.0) / 100.0 for t in self.trades]

        res = tester.run_permutation_drawdown_test(
            trade_returns=trade_returns, num_simulations=num_simulations, initial_equity=initial_eq
        )
        self.monte_carlo_results = {
            "var_95_drawdown_pct": res.get("var_95_drawdown_pct", 0.0),
            "var_99_drawdown_pct": res.get("var_99_drawdown_pct", 0.0),
            "max_simulated_dd_pct": res.get("max_simulated_dd_pct", 0.0),
            "ruin_probability_pct": res.get("ruin_probability_pct", 0.0),
        }
        return self.monte_carlo_results

    def _resample_daily_returns(self, initial_equity: float) -> List[float]:
        """
        Resamples the irregular trade equity curve into calendar daily returns.
        Never falls back to per-trade returns when date bounds are missing (prevents Sharpe inflation).
        """
        eff_start = self.start_date
        eff_end = self.end_date
        if (not eff_start or not eff_end or eff_start >= eff_end) and self.trades:
            times = []
            for t in self.trades:
                for attr in ("entry_time", "exit_time"):
                    val = getattr(t, attr, None)
                    if isinstance(val, datetime):
                        times.append(val)
            if len(times) >= 2:
                eff_start = min(times)
                eff_end = max(times)

        if not eff_start or not eff_end or eff_start >= eff_end:
            return []

        start_dt = eff_start.date() if isinstance(eff_start, datetime) else eff_start
        end_dt = eff_end.date() if isinstance(eff_end, datetime) else eff_end

        total_days = max(1, (end_dt - start_dt).days + 1)
        daily_equity: Dict[str, float] = {}

        # Fill end-of-day equity for each trade exit date
        current_eq = initial_equity
        for point in self.equity_curve:
            if isinstance(point, dict):
                ts = point.get("timestamp")
                eq = point.get("equity", current_eq)
                if ts:
                    if isinstance(ts, datetime):
                        dt = ts.date()
                    elif isinstance(ts, str):
                        try:
                            dt = datetime.fromisoformat(ts.replace("Z", "+00:00")).date()
                        except Exception:
                            try:
                                dt = datetime.strptime(ts[:10], "%Y-%m-%d").date()
                            except Exception:
                                dt = start_dt
                    else:
                        dt = start_dt
                    daily_equity[dt.isoformat()] = eq
                    current_eq = eq

        # Build continuous day series (preserve weekends if crypto was traded or weekend equity shifted)
        crypto_symbols = ("BTC", "ETH", "SOL", "XRP", "BNB")
        has_crypto = bool(self.trades) and any(any(c in t.symbol.upper() for c in crypto_symbols) for t in self.trades)

        full_series: List[float] = []
        running_eq = initial_equity
        for d in range(total_days):
            cur_date = start_dt + timedelta(days=d)
            day_date = cur_date.isoformat()

            is_weekend = cur_date.weekday() >= 5
            has_weekend_activity = day_date in daily_equity

            # If not crypto and it's weekend with no trading activity, skip
            if is_weekend and not has_crypto and not has_weekend_activity:
                continue

            if day_date in daily_equity:
                running_eq = daily_equity[day_date]
            full_series.append(running_eq)

        # Compute daily returns
        daily_rets = []
        for i in range(1, len(full_series)):
            prev = full_series[i - 1]
            curr = full_series[i]
            r = (curr - prev) / prev if prev > 0 else 0.0
            daily_rets.append(float(r))

        return daily_rets

    def to_dict(self) -> Dict[str, Any]:
        """Returns comprehensive dictionary of calculated metrics."""
        return {
            "total_trades": getattr(self.run, "total_trades", 0),
            "win_rate": getattr(self.run, "win_rate", 0.0),
            "win_rate_ci_95": (round(self.wilson_lower * 100, 1), round(self.wilson_upper * 100, 1)),
            "profit_factor": getattr(self.run, "profit_factor", 0.0),
            "sharpe_ratio": getattr(self.run, "sharpe_ratio", 0.0),
            "sortino_ratio": self.sortino_ratio,
            "calmar_ratio": self.calmar_ratio,
            "omega_ratio": self.omega_ratio,
            "cvar_95_pct": self.cvar_95,
            "ulcer_index": self.ulcer_index,
            "expectancy_r": self.expectancy_r,
            "max_drawdown_pct": getattr(self.run, "max_drawdown_pct", 0.0),
            "final_equity": getattr(self.run, "final_equity", 10000.0),
            "initial_equity": getattr(self.run, "initial_equity", 10000.0),
            "monte_carlo": getattr(self, "monte_carlo_results", {}),
            "benchmark_metrics": self.benchmark_metrics or {},
        }

    def compute_benchmark_comparison(
        self,
        benchmark_returns: Optional[List[float]] = None,
        benchmark_symbol: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """Compute benchmark-relative metrics via BenchmarkTracker when benchmark returns exist."""
        b_rets = benchmark_returns if benchmark_returns is not None else self.benchmark_returns
        if not b_rets:
            return None
        from monika.application.backtest.benchmark_tracker import BenchmarkTracker

        initial_eq = float(getattr(self.run, "initial_equity", 10000.0) or 10000.0)
        strat_rets = self._resample_daily_returns(initial_eq)
        if not strat_rets:
            return None
        tracker = BenchmarkTracker(benchmark_symbol=benchmark_symbol or self.benchmark_symbol)
        self.benchmark_metrics = tracker.compute_metrics(strat_rets, b_rets).to_dict()
        return self.benchmark_metrics

    def build_run_card(
        self,
        strategy_name: str,
        symbols: List[str],
        timeframe: str = "H1",
        data_objects: Optional[List[Any]] = None,
    ) -> Any:
        """Build a signed BacktestRunCard with SHA-256 provenance."""
        from monika.core.telemetry.run_card import (
            BacktestRunCard,
            CostAssumptions,
            QuantitativeMetrics,
            _get_git_info,
            compute_data_fingerprint,
        )
        from monika.core.paths import get_repo_root

        git_commit = _get_git_info(str(get_repo_root())).get("commit_hash", "unknown")
        initial_eq = float(getattr(self.run, "initial_equity", 10000.0) or 10000.0)
        final_eq = float(getattr(self.run, "final_equity", initial_eq) or initial_eq)
        total_ret = ((final_eq - initial_eq) / initial_eq) * 100.0 if initial_eq > 0 else 0.0
        wins = sum(1 for t in self.trades if (getattr(t, "pnl_usd", None) or getattr(t, "pnl_pct", 0.0) or 0.0) > 0)
        card = BacktestRunCard(
            run_id=str(getattr(self.run, "id", "bt_run")),
            strategy_name=strategy_name,
            git_commit=git_commit,
            created_at=datetime.now(timezone.utc).isoformat(),
            symbols=symbols,
            timeframe=timeframe,
            start_date=self.start_date.isoformat()
            if isinstance(self.start_date, datetime)
            else str(self.start_date or ""),
            end_date=self.end_date.isoformat() if isinstance(self.end_date, datetime) else str(self.end_date or ""),
            data_fingerprint=compute_data_fingerprint(data_objects or []),
            cost_assumptions=CostAssumptions(),
            metrics=QuantitativeMetrics(
                sharpe_ratio=float(getattr(self.run, "sharpe_ratio", 0.0) or 0.0),
                sortino_ratio=float(self.sortino_ratio),
                calmar_ratio=float(self.calmar_ratio),
                max_drawdown_pct=float(getattr(self.run, "max_drawdown_pct", 0.0) or 0.0),
                total_return_pct=round(total_ret, 2),
                win_rate_pct=float(getattr(self.run, "win_rate", 0.0) or 0.0),
                profit_factor=float(getattr(self.run, "profit_factor", 0.0) or 0.0),
                total_trades=int(getattr(self.run, "total_trades", 0) or 0),
                winning_trades=wins,
                losing_trades=max(0, len(self.trades) - wins),
                cvar_95_pct=float(self.cvar_95),
            ),
        )
        return card.finalize()

    def print_summary(self):
        """Prints the summary report to console."""
        import sys

        lines = [
            "",
            "=" * 55,
            f"  INSTITUTIONAL BACKTEST REPORT ({self.run.mode.upper()} MODE)",
            "=" * 55,
        ]
        if self.run.start_date and self.run.end_date:
            lines.append(
                f"Period:       {self.run.start_date.strftime('%Y-%m-%d')} to {self.run.end_date.strftime('%Y-%m-%d')}"
            )
        lines.extend(
            [
                f"Total Trades: {self.run.total_trades}",
                f"Win Rate:     {self.run.win_rate:.2f}% (95% CI: {self.wilson_lower * 100:.1f}% - {self.wilson_upper * 100:.1f}%)",
                f"Profit Factor:{self.run.profit_factor:.2f}",
                f"Sharpe (Ann): {self.run.sharpe_ratio:.2f}",
                f"Sortino:      {self.sortino_ratio:.2f}",
                f"Calmar:       {self.calmar_ratio:.2f}",
                f"Omega:        {self.omega_ratio:.2f}",
                f"CVaR (95%):   {self.cvar_95:.2f}%",
                f"Ulcer Index:  {self.ulcer_index:.2f}",
                f"Expectancy:   {self.expectancy_r:.2f} R",
                f"Max Drawdown: {self.run.max_drawdown_pct:.2f}%",
            ]
        )
        if hasattr(self, "monte_carlo_results") and self.monte_carlo_results:
            lines.append(f"MC 95% VaR DD:{self.monte_carlo_results.get('var_95_drawdown_pct', 0.0):.2f}%")
        lines.extend(
            [
                f"Initial Eq:   ${self.run.initial_equity:,.2f}",
                f"Final Equity: ${self.run.final_equity:,.2f}",
                "=" * 55,
                "",
            ]
        )
        sys.stdout.write("\n".join(lines) + "\n")
