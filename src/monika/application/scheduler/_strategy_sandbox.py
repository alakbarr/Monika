"""Sandbox compilation, canary evaluation, and backtest/walk-forward runners for synthesized strategies."""

import asyncio
import builtins
import inspect
import logging
import math
import os
import subprocess
import sys
from datetime import datetime
from typing import Any, Dict, List, Optional, Type

import numpy as np

from monika.application.analysis.strategies.base_strategy import EdgeSignal, EdgeStrategy
from monika.application.analysis.strategies.hypothesis_registry import HypothesisStatus

logger = logging.getLogger("TradingAgent.StrategySynthesisScheduler")


def compile_strategy_class_detailed(
    scheduler: Any,
    code_str: str,
    class_name: str,
) -> tuple[Optional[Type[EdgeStrategy]], str]:
    """
    Compiles sanitized code in a restricted namespace and retrieves the EdgeStrategy subclass.
    Auto-injects strategy_id, applicable_symbols, and polymorphic safe_init.
    Returns (strat_cls, error_reason).
    """
    from monika.application.scheduler import strategy_synthesis_scheduler as _sss

    code_str = scheduler.sanitize_strategy_code(code_str)
    is_safe, safety_err = scheduler.validate_code_safety_detailed(code_str)
    if not is_safe:
        return None, safety_err

    safe_builtins = dict(builtins.__dict__)
    for dangerous in (
        "eval",
        "exec",
        "compile",
        "open",
        "input",
        "breakpoint",
        "globals",
        "locals",
        "vars",
        "getattr",
        "setattr",
        "delattr",
    ):
        safe_builtins.pop(dangerous, None)

    def safe_getattr(obj: Any, name: str, default: Any = None) -> Any:
        if not isinstance(name, str) or name.startswith("__") or name in scheduler.DISALLOWED_CALL_ATTRS:
            raise PermissionError(f"Access to attribute '{name}' is restricted.")
        return getattr(obj, name, default)

    safe_builtins["getattr"] = safe_getattr

    real_import = builtins.__import__

    def safe_import(name, globals=None, locals=None, fromlist=(), level=0):
        from monika.application.scheduler.synthesis_validator import ALLOWED_EXACT_MODULES

        if name == "analysis" or name.startswith("analysis."):
            raise ImportError(f"Legacy unprefixed import '{name}' is restricted.")
        root = name.split(".")[0].strip()
        if name not in ALLOWED_EXACT_MODULES and (not root or root not in scheduler.ALLOWED_MODULE_ROOTS):
            raise ImportError(f"Import of '{name}' is restricted in synthesized strategies.")
        return real_import(name, globals, locals, fromlist, level)

    safe_builtins["__import__"] = safe_import

    import decimal as _decimal
    import logging as _logging

    sandbox_symbols = _sss._research_store().get_sandbox_query_symbols()
    namespace: Dict[str, Any] = {
        "__builtins__": safe_builtins,
        "EdgeStrategy": EdgeStrategy,
        "EdgeSignal": EdgeSignal,
        **sandbox_symbols,
        "math": math,
        "np": np,
        "logging": _logging,
        "decimal": _decimal,
        "Optional": Optional,
        "Dict": Dict,
        "Any": Any,
        "List": List,
    }

    try:
        from monika.core.paths import get_repo_root

        sandbox_harness = (
            "import sys\n"
            "from monika.application.analysis.strategies.base_strategy import EdgeStrategy, EdgeSignal\n"
            "code_src = sys.stdin.buffer.read().decode('utf-8')\n"
            "ns = {'EdgeStrategy': EdgeStrategy, 'EdgeSignal': EdgeSignal}\n"
            "exec(compile(code_src, '<synthesized_sandbox>', 'exec'), ns)\n"
        )
        env_sub = dict(os.environ)
        env_sub["PYTHONUTF8"] = "1"
        env_sub["PYTHONIOENCODING"] = "utf-8"
        src_root = str(get_repo_root() / "src")
        existing_pp = env_sub.get("PYTHONPATH", "")
        env_sub["PYTHONPATH"] = f"{src_root}{os.pathsep}{existing_pp}" if existing_pp else src_root
        try:
            proc = subprocess.run(
                [sys.executable, "-c", sandbox_harness],
                input=code_str,
                text=True,
                encoding="utf-8",
                errors="replace",
                capture_output=True,
                timeout=12.0,
                env=env_sub,
                check=False,
            )
        except subprocess.TimeoutExpired:
            msg = "Strategy code timed out during isolated subprocess compilation (timeout=12s)."
            logger.error("[StrategySynthesis] %s", msg)
            return None, msg
        if proc.returncode != 0:
            err_tail = (proc.stderr or proc.stdout or "").strip()[-400:]
            msg = f"Strategy failed isolated subprocess compilation: {err_tail or proc.returncode}"
            logger.warning("[StrategySynthesis] %s", msg)
            return None, msg

        compiled = compile(code_str, filename="<synthesized_strategy>", mode="exec")
        exec(compiled, namespace)
        strat_cls = namespace.get(class_name)
        if (
            not strat_cls
            or not isinstance(strat_cls, type)
            or not issubclass(strat_cls, EdgeStrategy)
            or strat_cls is EdgeStrategy
        ):
            if class_name.startswith("SynthesizedStrategy_"):
                candidates = [
                    v
                    for k, v in namespace.items()
                    if isinstance(v, type)
                    and issubclass(v, EdgeStrategy)
                    and v is not EdgeStrategy
                    and v.__name__.startswith("SynthesizedStrategy_")
                ]
                if len(candidates) >= 1:
                    strat_cls = candidates[0]

        if (
            not strat_cls
            or not isinstance(strat_cls, type)
            or not issubclass(strat_cls, EdgeStrategy)
            or strat_cls is EdgeStrategy
        ):
            msg = f"'{class_name}' is not a valid EdgeStrategy subclass."
            logger.warning(f"[StrategySynthesis] {msg}")
            return None, msg

        if getattr(strat_cls, "__abstractmethods__", None) and "evaluate" in strat_cls.__abstractmethods__:
            candidate_aliases = [
                "generate_signals",
                "generate_signal",
                "calculate_signals",
                "calculate_signal",
                "compute_signals",
                "compute_signal",
                "get_signal",
                "get_signals",
                "evaluate_strategy",
                "evaluate_symbol",
                "evaluate_market",
                "analyze",
                "execute",
                "run",
                "produce_signal",
                "entry_signal",
                "on_bar",
                "on_candle",
                "process",
                "predict",
                "trade",
                "calculate",
            ]

            for alias in ["evaluate"] + candidate_aliases:
                if alias in namespace and callable(namespace[alias]):
                    setattr(strat_cls, "evaluate", namespace[alias])
                    strat_cls.__abstractmethods__ = strat_cls.__abstractmethods__ - {"evaluate"}
                    break

            if getattr(strat_cls, "__abstractmethods__", None) and "evaluate" in strat_cls.__abstractmethods__:
                for alias in candidate_aliases:
                    if hasattr(strat_cls, alias) and callable(getattr(strat_cls, alias)):
                        setattr(strat_cls, "evaluate", getattr(strat_cls, alias))
                        strat_cls.__abstractmethods__ = strat_cls.__abstractmethods__ - {"evaluate"}
                        break

            if getattr(strat_cls, "__abstractmethods__", None) and "evaluate" in strat_cls.__abstractmethods__:
                custom_callables = [
                    attr_val
                    for attr_name, attr_val in strat_cls.__dict__.items()
                    if callable(attr_val)
                    and not attr_name.startswith("__")
                    and attr_name not in ("strategy_id", "applicable_symbols", "compatible_regimes", "factor_family")
                ]
                if len(custom_callables) == 1:
                    setattr(strat_cls, "evaluate", custom_callables[0])
                    strat_cls.__abstractmethods__ = strat_cls.__abstractmethods__ - {"evaluate"}

        if getattr(strat_cls, "__abstractmethods__", None):
            missing_set = set(strat_cls.__abstractmethods__)
            msg = f"'{class_name}' cannot be compiled: missing abstract method(s): {missing_set}"
            logger.warning(f"[StrategySynthesis] {msg}")
            return None, msg

        if not getattr(strat_cls, "strategy_id", None):
            strat_cls.strategy_id = class_name.replace("SynthesizedStrategy_", "")
        if not getattr(strat_cls, "applicable_symbols", None):
            strat_cls.applicable_symbols = set()
        if not getattr(strat_cls, "compatible_regimes", None):
            strat_cls.compatible_regimes = {"TREND", "STRONG_TREND", "RANGE", "WEAK_TREND", "VOLATILE_CHOP"}
        if not getattr(strat_cls, "factor_family", None):
            strat_cls.factor_family = "trend"

        orig_init = strat_cls.__init__

        def safe_init(self, settings=None, *args, **kwargs):
            try:
                orig_init(self, settings, *args, **kwargs)
            except TypeError:
                kw = dict(kwargs)
                if "settings" not in kw and settings is not None:
                    kw["settings"] = settings
                try:
                    orig_init(self, **kw)
                except TypeError:
                    try:
                        orig_init(self, **kwargs)
                    except TypeError:
                        orig_init(self)
            if settings is not None:
                self.settings = settings
            elif not hasattr(self, "settings") or self.settings is None:
                self.settings = {}

        strat_cls.__init__ = safe_init

        orig_evaluate = strat_cls.evaluate
        eval_params = inspect.signature(orig_evaluate).parameters
        accepts_as_of = "as_of" in eval_params or any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in eval_params.values()
        )

        async def safe_evaluate(self, session, symbol, settings, as_of: Optional[datetime] = None):
            try:
                if accepts_as_of:
                    raw_res = orig_evaluate(self, session, symbol, settings, as_of=as_of)
                else:
                    raw_res = orig_evaluate(self, session, symbol, settings)

                if inspect.isawaitable(raw_res):
                    res = await raw_res
                else:
                    res = raw_res

                if res is None:
                    sid = getattr(self, "strategy_id", class_name)
                    return EdgeSignal(
                        strategy_id=sid,
                        symbol=symbol,
                        direction=None,
                        valid=False,
                        confidence=0.0,
                        rationale="Evaluation completed without returning a signal",
                        tags=["empty_signal"],
                    )
                if getattr(res, "valid", False) and getattr(res, "direction", None) not in ("buy", "sell"):
                    res.valid = False
                return res
            except Exception as eval_err:
                sid = getattr(self, "strategy_id", class_name)
                logger.warning(f"[{sid}] evaluate runtime error for {symbol} (caught by safe_evaluate): {eval_err}")
                return EdgeSignal(
                    strategy_id=sid,
                    symbol=symbol,
                    direction=None,
                    valid=False,
                    confidence=0.0,
                    rationale=f"Evaluation failed: {eval_err}",
                    tags=["evaluation_error"],
                )

        setattr(strat_cls, "evaluate", safe_evaluate)
        strat_cls.__abstractmethods__ = frozenset()
        return strat_cls, ""
    except Exception as e:
        msg = f"Compilation failed for {class_name}: {e}"
        logger.warning(f"[StrategySynthesis] {msg}")
        return None, msg


def run_backtest_sandbox(
    scheduler: Any,
    strategy_cls: Type[EdgeStrategy],
    symbol: str,
    simulated_returns: Optional[List[float]] = None,
    window_days: Optional[float] = None,
) -> Dict[str, float]:
    """
    Tests the strategy in an institutional backtest sandbox.
    Calculates Annualized Sharpe via `compute_trade_statistics`, Max Drawdown %, Win Rate %, and Trade Count.
    """
    from monika.application.backtest.performance_metrics import compute_trade_statistics

    returns = list(simulated_returns) if simulated_returns is not None else []
    if not returns:
        return {"sharpe": 0.0, "max_drawdown_pct": 0.0, "win_rate_pct": 0.0, "trades": 0}

    eff_window = window_days
    if eff_window is None and hasattr(scheduler, "_last_simulation_window_days"):
        eff_window = scheduler._last_simulation_window_days
    stats = compute_trade_statistics(returns, window_days=eff_window)
    if stats["annualized_sharpe"] is not None:
        sharpe = float(stats["annualized_sharpe"])
    else:
        sharpe = round(float(stats["per_trade_sharpe"] * math.sqrt(252.0)), 2)

    equity = 1.0
    peak = 1.0
    max_dd = 0.0
    wins = 0

    for r in returns:
        if r > 0:
            wins += 1
        equity *= 1.0 + r
        if equity > peak:
            peak = equity
        dd = ((peak - equity) / peak) * 100.0 if peak > 0 else 0.0
        if dd > max_dd:
            max_dd = dd

    win_rate_pct = round((wins / len(returns)) * 100.0, 2)

    return {
        "sharpe": sharpe,
        "max_drawdown_pct": round(max_dd, 2),
        "win_rate_pct": win_rate_pct,
        "trades": len(returns),
    }


async def run_historical_simulation(
    scheduler: Any,
    strategy_cls: Type[EdgeStrategy],
    symbol: str,
    lookback_candles: int = 1500,
    min_candles: int = 60,
) -> List[float]:
    """Simulate candidate EdgeStrategy bar-by-bar across historical PriceOHLCV candles."""
    from monika.application.backtest.isolated_strategy_harness import IsolatedStrategyBacktestHarness
    from monika.application.backtest.performance_metrics import window_days_from_trades
    from monika.application.scheduler import strategy_synthesis_scheduler as _sss

    scheduler._last_simulation_window_days = None
    harness = IsolatedStrategyBacktestHarness(
        strategy=strategy_cls,
        symbol=symbol,
        settings=scheduler.settings,
        fail_fast_on_error=True,
    )

    try:
        async with _sss.get_session() as session:
            metrics = await harness.run_single_window(
                session=session,
                lookback_candles=lookback_candles,
                min_candles=min_candles,
            )
            scheduler._last_simulation_window_days = window_days_from_trades(metrics.trades)
            return [round(t.pnl_pct / 100.0, 5) for t in metrics.trades]
    except Exception as e:
        logger.warning(f"[StrategySynthesis] Historical harness simulation error for {symbol}: {e}")
        return []


def run_walk_forward_validation(
    scheduler: Any,
    strategy_cls: Type[EdgeStrategy],
    symbol: str,
    returns: Optional[List[float]] = None,
    split_ratio: float = 0.60,
) -> Dict[str, Any]:
    """Institutional Walk-Forward Validation splitting returns into IS (60%) and OOS (40%)."""
    if returns is None:
        return {
            "passed": False,
            "is_sharpe": 0.0,
            "oos_sharpe": 0.0,
            "wfe": 0.0,
            "reason": "No returns provided for walk-forward validation",
        }

    if len(returns) < 4:
        return {
            "passed": False,
            "is_sharpe": 0.0,
            "oos_sharpe": 0.0,
            "wfe": 0.0,
            "reason": f"Sample size too small ({len(returns)} < 4 trades) for walk-forward validation",
        }

    split_idx = max(2, int(len(returns) * split_ratio))
    if split_idx >= len(returns):
        split_idx = len(returns) - 1
    is_returns = returns[:split_idx]
    oos_returns = returns[split_idx:]

    is_metrics = scheduler.run_backtest_sandbox(strategy_cls, symbol, simulated_returns=is_returns)
    oos_metrics = scheduler.run_backtest_sandbox(strategy_cls, symbol, simulated_returns=oos_returns)

    is_sharpe = is_metrics["sharpe"]
    oos_sharpe = oos_metrics["sharpe"]

    if is_sharpe <= 0.1:
        wfe = 0.0
    else:
        wfe = round(float(max(0.0, oos_sharpe) / is_sharpe), 2)
    passed = (oos_sharpe >= scheduler.min_walk_forward_sharpe) and (wfe >= scheduler.min_walk_forward_efficiency)

    return {
        "passed": passed,
        "is_sharpe": is_sharpe,
        "oos_sharpe": oos_sharpe,
        "wfe": wfe,
        "is_trades": len(is_returns),
        "oos_trades": len(oos_returns),
    }


async def verify_candidate_canary(
    scheduler: Any,
    strat_cls: Type[EdgeStrategy],
    class_name: str,
    symbol: str,
    hypothesis_id: str,
) -> bool:
    """Instantiate and run canary evaluation on dummy slice session before backtesting."""
    from monika.application.scheduler import strategy_synthesis_scheduler as _sss

    try:
        test_instance = strat_cls(scheduler.settings)
        assert test_instance is not None
        mock_candles = _sss._research_store().build_canary_candles(symbol, timeframe="H1", count=120)
        canary_session: Any = _sss.HistoricalSliceSession(mock_candles)
        try:
            canary_sig = await asyncio.wait_for(
                test_instance.evaluate(canary_session, symbol, scheduler.settings),
                timeout=5.0,
            )
        except asyncio.TimeoutError:
            logger.warning(f"[StrategySynthesis] Canary evaluation timed out (> 5.0s) for {class_name}")
            scheduler.hypothesis_registry.update_status(
                hypothesis_id,
                HypothesisStatus.REJECTED,
                invalidation_notes="Canary evaluation timed out (> 5.0s)",
            )
            return False
        if canary_sig is not None:
            if not isinstance(canary_sig, EdgeSignal):
                logger.warning(
                    f"[StrategySynthesis] Canary evaluation returned non-EdgeSignal for {class_name}: {type(canary_sig)}"
                )
                scheduler.hypothesis_registry.update_status(
                    hypothesis_id,
                    HypothesisStatus.REJECTED,
                    invalidation_notes=f"Canary evaluation returned non-EdgeSignal: {type(canary_sig)}",
                )
                return False
            if "error" in getattr(canary_sig, "tags", []) or "evaluation_error" in getattr(canary_sig, "tags", []):
                logger.warning(
                    f"[StrategySynthesis] Canary evaluation produced error signal for {class_name}: {canary_sig.rationale}"
                )
                scheduler.hypothesis_registry.update_status(
                    hypothesis_id,
                    HypothesisStatus.REJECTED,
                    invalidation_notes=f"Canary evaluation produced error signal: {canary_sig.rationale}",
                )
                return False
            if getattr(canary_sig, "valid", False) and getattr(canary_sig, "direction", None) not in ("buy", "sell"):
                logger.warning(
                    f"[StrategySynthesis] Canary evaluation valid=True without directional bias ('buy'/'sell') for {class_name}"
                )
                scheduler.hypothesis_registry.update_status(
                    hypothesis_id,
                    HypothesisStatus.REJECTED,
                    invalidation_notes="Canary evaluation valid=True without directional bias ('buy'/'sell')",
                )
                return False
        return True
    except Exception as canary_err:
        logger.warning(f"[StrategySynthesis] Canary check failed for {class_name}: {canary_err}")
        scheduler.hypothesis_registry.update_status(
            hypothesis_id,
            HypothesisStatus.REJECTED,
            invalidation_notes=f"Canary check failed: {canary_err}",
        )
        return False


async def run_walk_forward_gate(
    scheduler: Any,
    strat_cls: Type[EdgeStrategy],
    strategy_id: str,
    symbol: str,
    returns: List[float],
    simulated_returns: Optional[List[float]],
    hypothesis_id: str,
) -> bool:
    """Run walk-forward gating (simulated or historical harness) and reject hypothesis if failed."""
    from monika.application.scheduler import strategy_synthesis_scheduler as _sss

    if simulated_returns is not None:
        wf_res = scheduler.run_walk_forward_validation(strat_cls, symbol, returns=returns)
    else:
        from monika.application.backtest.isolated_strategy_harness import IsolatedStrategyBacktestHarness

        harness = IsolatedStrategyBacktestHarness(
            strategy=strat_cls,
            symbol=symbol,
            settings=scheduler.settings,
            fail_fast_on_error=True,
        )
        try:
            async with _sss.get_session() as session:
                wf_res = await harness.run_walk_forward(
                    session=session,
                    n_folds=4,
                    is_ratio=0.65,
                    total_candles=1500,
                    min_candles=60,
                    trial_counter=10,
                )
        except Exception as wf_err:
            logger.warning(f"[StrategySynthesis] Walk-Forward validation failed for {strategy_id}: {wf_err}")
            wf_res = {"passed": False, "reason": str(wf_err)}

    if not wf_res.get("passed", False):
        reason = (
            f"Rejected by Walk-Forward Gating: "
            f"OOS Sharpe={wf_res.get('oos_sharpe', wf_res.get('aggregate_oos_sharpe', 0.0)):.2f}, "
            f"WFE={wf_res.get('wfe', wf_res.get('overall_wfe', 0.0)):.2f}"
        )
        logger.info(f"[StrategySynthesis] Candidate '{strategy_id}' {reason}")
        metrics_summary = {k: v for k, v in wf_res.items() if k != "all_oos_trades"}
        scheduler.hypothesis_registry.update_status(
            hypothesis_id,
            HypothesisStatus.REJECTED,
            invalidation_notes=reason,
            metrics=metrics_summary,
        )
        return False

    logger.info(
        f"[StrategySynthesis] Candidate '{strategy_id}' passed Walk-Forward Gating: "
        f"OOS Sharpe={wf_res.get('oos_sharpe', wf_res.get('aggregate_oos_sharpe', 0.0)):.2f}, "
        f"WFE={wf_res.get('wfe', wf_res.get('overall_wfe', 0.0)):.2f}"
    )
    return True


async def persist_candidate(scheduler: Any, candidate: Any) -> None:
    """Persists synthesized candidate into DB SystemConfig and ActivityLog."""
    import json

    from monika.application.scheduler import strategy_synthesis_scheduler as _sss

    try:
        store = _sss._research_store()
        async with _sss.get_session() as session:
            config_key = f"synthesized_strategy_{candidate.strategy_id}"
            config_val = json.dumps(candidate.to_dict())
            await store.upsert_system_config(key=config_key, value=config_val, tx=session)

            try:
                from monika.application.analysis.strategies.decay_monitor import get_strategy_decay_monitor

                decay_mon = get_strategy_decay_monitor()
                decay_mon.register_incubating_strategy(candidate.strategy_id, is_paper=True)
                await decay_mon.save_to_db(session)
                logger.info(
                    f"[StrategySynthesis] Registered '{candidate.strategy_id}' as incubating "
                    f"(requires {decay_mon.MIN_INCUBATION_TRADES} paper trades before live execution)."
                )
            except Exception as d_err:
                logger.debug(f"[StrategySynthesis] Failed to register incubating strategy in decay monitor: {d_err}")

            await store.add_activity_log(
                category="strategy",
                description=(
                    f"Autonomous Strategy Synthesized & Deployed [INCUBATING]: {candidate.strategy_id} "
                    f"Sharpe={candidate.sharpe_ratio:.2f}, MaxDD={candidate.max_drawdown_pct:.1f}%, "
                    f"WR={candidate.win_rate_pct:.1f}%"
                ),
                actor="strategy_synthesis_scheduler",
                related_id=None,
                tx=session,
            )
            await store.commit_tx(session)
            logger.info(f"[StrategySynthesis] Persisted strategy {candidate.strategy_id} to DB.")

        if scheduler.notifier and hasattr(scheduler.notifier, "send_info"):
            from monika.application.analysis.strategies.decay_monitor import StrategyDecayMonitor

            incubation_trades = getattr(StrategyDecayMonitor, "MIN_INCUBATION_TRADES", 15)
            await scheduler.notifier.send_info(
                f"[CATATAN] <b>Autonomous Strategy Synthesized & Deployed!</b>\n"
                f"<b>ID:</b> <code>{candidate.strategy_id}</code>\n"
                f"<b>Status:</b>  <b>INCUBATING (PAPER TRADING)</b>\n"
                f"<b>Symbol:</b> {candidate.symbol}\n"
                f"<b>Sharpe:</b> <code>{candidate.sharpe_ratio:.2f}</code> (Target &gt;= {scheduler.min_sharpe})\n"
                f"<b>Max Drawdown:</b> <code>{candidate.max_drawdown_pct:.1f}%</code> (Limit &lt;= {scheduler.max_drawdown_pct}%)\n"
                f"<b>Win Rate:</b> <code>{candidate.win_rate_pct:.1f}%</code> ({candidate.total_trades} trades)\n"
                f"Registered into StrategyRegistry for paper incubation (min {incubation_trades} paper trades before live execution)."
            )
    except Exception as e:
        logger.warning(f"[StrategySynthesis] Failed persisting candidate {candidate.strategy_id}: {e}")
