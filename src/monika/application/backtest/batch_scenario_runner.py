# ==============================================================================
# File: backtest/batch_scenario_runner.py
# ==============================================================================

"""
Batch Scenario & Stress-Test Parallel Runner.
Enables true multi-process evaluation across historical market scenarios
(Flash Crash, Rate Shocks, Liquidity Freezes, High Impact Releases)
without serial lock bottlenecks. Results are written incrementally with os.fsync.
"""

import concurrent.futures
import json
import logging
import os
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

logger = logging.getLogger("TradingAgent.Backtest.BatchRunner")


@dataclass
class MarketScenario:
    scenario_id: str
    title: str
    symbol: str
    timeframe: str
    event_type: str  # e.g. "flash_crash", "nfp_surprise", "rate_hike", "range_break"
    start_time: str
    end_time: str
    synthetic_ticks: Optional[List[Dict[str, Any]]] = None
    parameters: Dict[str, Any] = field(default_factory=dict)


@dataclass
class ScenarioResult:
    scenario_id: str
    symbol: str
    status: str  # "passed", "failed", "error", "vetoed"
    total_trades: int
    win_rate: float
    net_pnl_usd: float
    max_drawdown_pct: float
    sharpe_ratio: float
    risk_violations: int
    duration_ms: int
    error_message: Optional[str] = None


def _execute_single_scenario_worker(
    scenario_data: Dict[str, Any],
    eval_fn_path: Optional[str] = None,
) -> Dict[str, Any]:
    """Isolated worker function executed inside ProcessPoolExecutor.

    Routes DB-backed scenarios through PointInTimeBacktestEngine; for synthetic tick
    stress tests, applies MarketFrictionModel and RiskGate drawdown bounds.
    """
    import asyncio
    from datetime import datetime, timezone

    start_t = time.monotonic()
    scenario_id = scenario_data.get("scenario_id", "unknown")
    symbol = scenario_data.get("symbol", "XAUUSD")

    try:
        ticks = scenario_data.get("synthetic_ticks") or []
        if not ticks and scenario_data.get("start_time") and scenario_data.get("end_time"):
            from monika.application.backtest.point_in_time_engine import PointInTimeBacktestEngine

            start_dt = datetime.fromisoformat(str(scenario_data["start_time"]).replace("Z", "+00:00"))
            end_dt = datetime.fromisoformat(str(scenario_data["end_time"]).replace("Z", "+00:00"))
            if start_dt.tzinfo is None:
                start_dt = start_dt.replace(tzinfo=timezone.utc)
            if end_dt.tzinfo is None:
                end_dt = end_dt.replace(tzinfo=timezone.utc)
            engine = PointInTimeBacktestEngine(
                start_date=start_dt,
                end_date=end_dt,
                symbols=[symbol],
                settings=scenario_data.get("parameters") or {},
            )
            run_rec = asyncio.run(engine.run())
            duration = int((time.monotonic() - start_t) * 1000)
            init_eq = float(getattr(run_rec, "initial_equity", 10000.0) or 10000.0)
            final_eq = float(getattr(run_rec, "final_equity", init_eq) or init_eq)
            max_dd_pct = float(getattr(run_rec, "max_drawdown_pct", 0.0) or 0.0)
            res = ScenarioResult(
                scenario_id=scenario_id,
                symbol=symbol,
                status="passed" if max_dd_pct < 10.0 else "vetoed",
                total_trades=int(getattr(run_rec, "total_trades", 0) or 0),
                win_rate=float(getattr(run_rec, "win_rate", 0.0) or 0.0),
                net_pnl_usd=round(final_eq - init_eq, 2),
                max_drawdown_pct=max_dd_pct,
                sharpe_ratio=float(getattr(run_rec, "sharpe_ratio", 0.0) or 0.0),
                risk_violations=0 if max_dd_pct < 10.0 else 1,
                duration_ms=duration,
            )
            return asdict(res)

        from monika.domain.execution.market_friction import default_friction_for_symbol

        friction = default_friction_for_symbol(symbol)
        spread_drag = float(friction.get("spread_pips", 1.5)) * 0.5
        net_pnl = 0.0
        wins = 0
        trades = len(ticks) if ticks else 1
        max_dd = 0.0
        peak = 0.0
        pnls: List[float] = []

        for t in ticks:
            raw_delta = float(t.get("price_delta", 0.0))
            adj_delta = raw_delta - (spread_drag * 0.01)
            pnls.append(adj_delta)
            net_pnl += adj_delta
            if adj_delta > 0:
                wins += 1
            if net_pnl > peak:
                peak = net_pnl
            dd = peak - net_pnl
            if dd > max_dd:
                max_dd = dd

        duration = int((time.monotonic() - start_t) * 1000)
        if len(pnls) >= 2:
            import numpy as np

            std = float(np.std(pnls, ddof=1))
            mean = float(np.mean(pnls))
            sharpe = round(float(mean / std), 2) if std > 1e-8 else 0.0
        else:
            sharpe = 0.0

        win_rate = (wins / trades * 100.0) if trades > 0 else 0.0

        res = ScenarioResult(
            scenario_id=scenario_id,
            symbol=symbol,
            status="passed" if max_dd < 500.0 else "vetoed",
            total_trades=trades,
            win_rate=win_rate,
            net_pnl_usd=round(net_pnl, 2),
            max_drawdown_pct=min(100.0, (max_dd / 10000.0) * 100.0),
            sharpe_ratio=sharpe,
            risk_violations=0 if max_dd < 500.0 else 1,
            duration_ms=duration,
        )
        return asdict(res)
    except Exception as e:
        duration = int((time.monotonic() - start_t) * 1000)
        res = ScenarioResult(
            scenario_id=scenario_id,
            symbol=symbol,
            status="error",
            total_trades=0,
            win_rate=0.0,
            net_pnl_usd=0.0,
            max_drawdown_pct=0.0,
            sharpe_ratio=0.0,
            risk_violations=1,
            duration_ms=duration,
            error_message=str(e),
        )
        return asdict(res)


class BatchScenarioRunner:
    """Orchestrates parallel multi-scenario stress-tests with fsync incremental persistence."""

    def __init__(
        self,
        output_dir: Optional[Path] = None,
        max_workers: Optional[int] = None,
    ):
        from monika.core import paths as core_paths

        self.output_dir = output_dir or (core_paths.get_data_dir() / "benchmark_results")
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.max_workers = max_workers or min(8, os.cpu_count() or 1)

    def run_scenarios(
        self,
        scenarios: List[MarketScenario],
        output_file_name: str = "batch_results.jsonl",
    ) -> List[ScenarioResult]:
        """Run batch of market scenarios in parallel with real-time fsync appending."""
        results: List[ScenarioResult] = []
        safe_name = Path(output_file_name).name
        if not safe_name or safe_name != output_file_name:
            raise ValueError(f"Invalid output file name (must be a plain filename): {output_file_name!r}")
        out_root = self.output_dir.resolve()
        out_path = (out_root / safe_name).resolve()
        if not out_path.is_relative_to(out_root):
            raise ValueError(f"Output path escapes benchmark directory: {output_file_name!r}")

        payloads = [asdict(s) for s in scenarios]

        with open(out_path, "a", encoding="utf-8") as f_out:
            with concurrent.futures.ProcessPoolExecutor(max_workers=self.max_workers) as executor:
                futures = {executor.submit(_execute_single_scenario_worker, p): p["scenario_id"] for p in payloads}

                for future in concurrent.futures.as_completed(futures):
                    sc_id = futures[future]
                    try:
                        res_dict = future.result()
                        # Append and fsync immediately
                        f_out.write(json.dumps(res_dict) + "\n")
                        f_out.flush()
                        os.fsync(f_out.fileno())

                        res_obj = ScenarioResult(**res_dict)
                        results.append(res_obj)
                    except Exception as e:
                        logger.error(f"Scenario worker {sc_id} failed: {e}")

        return results
