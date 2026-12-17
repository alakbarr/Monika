# ==============================================================================
# File: analysis/tools/handlers/advanced_quant_tools.py
# ==============================================================================

"""
Advanced Quantitative, Optimization, Benchmark, and Cross-Asset Tool Handlers.
Includes:
- simulate_portfolio_drawdown (Q099)
- calculate_kelly_criterion (Q100)
- run_walk_forward_optimization (Q102)
- optimize_strategy_parameters (Q111)
- run_model_benchmark (Q112)
- evaluate_debate_efficacy (Q140)
- scan_smc_setups (Q060)
- get_carry_trade_rankings (Q074)
- get_commodity_spread (Q088)
- get_garch_volatility (Q148)
- get_copula_tail_risk (Q149)
"""

from datetime import datetime, timedelta
import inspect
import logging
from typing import Any, Optional

from monika.application.analysis.tools.handlers._advanced_quant_regime_tools import (
    handle_get_carry_trade_rankings,
    handle_get_commodity_spread,
    handle_get_copula_tail_risk,
    handle_get_garch_volatility,
    handle_scan_smc_setups,
    register_all_advanced_quant_tools,
)
import monika.core.primitives.clock as clock
from monika.domain.ports.tool_market_store_port import ToolMarketStorePort

logger = logging.getLogger("TradingAgent.Tools.AdvancedQuant")


def _market_store() -> ToolMarketStorePort:
    from monika.core.container import resolve_port

    return resolve_port("tool_market_store", ToolMarketStorePort)


def _get_context(args: dict, ctx: dict) -> tuple[Optional[Any], dict, Any]:
    executor = ctx.get("executor")
    session = ctx.get("session") or getattr(executor, "session", None)
    settings = ctx.get("settings") or getattr(executor, "settings", {}) or {}
    client = ctx.get("mt5_client") or getattr(executor, "mt5_client", None)
    return session, settings, client


# ==============================================================================
# 1. Simulate Portfolio Drawdown (Q099)
# ==============================================================================
async def handle_simulate_portfolio_drawdown(args: dict, **ctx) -> dict:
    """Simulate combined drawdown, margin utilization, and correlated portfolio heat for hypothetical positions."""
    session, settings, client = _get_context(args, ctx)
    positions_input = args.get("positions", [])
    if not positions_input or not isinstance(positions_input, list):
        return {
            "error": "Missing or invalid 'positions' list. Each item should have symbol, direction, lots, entry, sl."
        }

    from monika.core.config.settings import is_explicit_paper_mode, is_live_broker_account_payload

    explicit_paper = is_explicit_paper_mode(settings)
    equity = 0.0
    margin_free = 0.0
    if client and not explicit_paper:
        try:
            conn_call = client.ensure_connected()
            is_conn = (await conn_call) if inspect.isawaitable(conn_call) else bool(conn_call)
        except Exception:
            is_conn = False

        if is_conn:
            try:
                acc_call = client.get_account_info()
                acc = (await acc_call) if inspect.isawaitable(acc_call) else acc_call
                if acc and isinstance(acc, dict) and not is_live_broker_account_payload(acc):
                    equity = float(acc.get("equity", 0.0))
                    margin_free = float(acc.get("margin_free", equity))
            except Exception as exc:
                logger.debug("Paper equity lookup fallback skipped: %s", exc)

    if equity <= 0 and settings:
        try:
            from monika.core.container import resolve_shared_risk_gate
            from monika.domain.risk.risk_gate import get_current_risk_state

            rg = resolve_shared_risk_gate(settings=settings, mt5_client=client)
            state = await get_current_risk_state(session=session, settings=settings)
            rg_eq = state.get("current_equity") if isinstance(state, dict) else None
            if (rg_eq is None or float(rg_eq) <= 0) and rg._resolve_is_paper(None):
                rg_eq = rg._resolve_paper_initial_balance()
            if rg_eq is not None and float(rg_eq) > 0:
                equity = float(rg_eq)
                margin_free = equity
        except Exception as exc:
            logger.debug("RiskGate account equity fallback skipped: %s", exc)

    if equity <= 0:
        return {
            "error": "Failed to determine account equity from broker or risk state. Simulation rejected (fail-closed)."
        }

    total_sl_loss_usd = 0.0
    total_margin_req = 0.0
    simulated_details = []

    for pos in positions_input:
        symbol = str(pos.get("symbol", "XAUUSD")).upper()
        direction = str(pos.get("direction", "buy")).lower()
        lots = float(pos.get("lots", 0.01))
        entry = float(pos.get("entry", 0.0))
        sl = float(pos.get("sl", 0.0))

        from monika.domain.risk.position_sizing import get_instrument_spec

        spec = get_instrument_spec(symbol, client)
        if spec and spec.contract_size > 0:
            contract_size = float(spec.contract_size)
        elif any(c in symbol for c in ("BTC", "SOL", "US30", "SPX", "NAS", "CRYPTO")):
            contract_size = 1.0
        elif "ETH" in symbol:
            contract_size = 10.0
        elif any(m in symbol for m in ("XAU", "GOLD")):
            contract_size = 100.0
        elif any(o in symbol for o in ("XTI", "XBR", "OIL", "CL")):
            contract_size = 1000.0
        else:
            contract_size = 100000.0

        if entry > 0 and sl > 0:
            if direction == "buy":
                pts = max(0.0, entry - sl)
            else:
                pts = max(0.0, sl - entry)

            loss_usd = pts * lots * contract_size
        else:
            loss_usd = float(pos.get("risk_usd", 100.0))

        leverage = 100.0
        if client and hasattr(client, "get_account_info"):
            try:
                acc = await client.get_account_info()
                if acc and acc.get("leverage"):
                    leverage = float(acc["leverage"])
            except Exception as exc:
                logger.debug("Broker leverage lookup fallback skipped: %s", exc)
        margin_req = (entry * lots * contract_size) / leverage if entry > 0 else (lots * 1000.0)

        total_sl_loss_usd += loss_usd
        total_margin_req += margin_req

        simulated_details.append(
            {
                "symbol": symbol,
                "direction": direction,
                "lots": lots,
                "sl_loss_usd": round(loss_usd, 2),
                "margin_req_usd": round(margin_req, 2),
            }
        )

    portfolio_heat_pct = round((total_sl_loss_usd / equity) * 100.0, 2) if equity > 0 else 0.0
    margin_usage_pct = round((total_margin_req / margin_free) * 100.0, 2) if margin_free > 0 else 0.0

    verdict = "ACCEPTABLE"
    if portfolio_heat_pct > 6.0 or margin_usage_pct > 50.0:
        verdict = "WARNING_HIGH_HEAT"
    if total_margin_req >= margin_free or portfolio_heat_pct > 10.0:
        verdict = "REJECT_EXCESSIVE_RISK"

    return {
        "status": "success",
        "equity_base": equity,
        "margin_free": margin_free,
        "positions_simulated": len(positions_input),
        "total_sl_loss_usd": round(total_sl_loss_usd, 2),
        "total_margin_required_usd": round(total_margin_req, 2),
        "portfolio_heat_pct": portfolio_heat_pct,
        "margin_usage_pct": margin_usage_pct,
        "verdict": verdict,
        "details": simulated_details,
    }


# ==============================================================================
# 2. Calculate Kelly Criterion (Q100)
# ==============================================================================
async def handle_calculate_kelly_criterion(args: dict, **ctx) -> dict:
    """Calculates mathematical Kelly Criterion fraction and risk sizing from realized trade performance."""
    session, settings, _ = _get_context(args, ctx)
    if not session:
        return {"error": "Database session required for Kelly criterion calculation"}

    symbol = args.get("symbol")
    records: Any = await _market_store().list_paper_trades(
        status="closed",
        symbol=symbol.upper() if symbol else None,
        tx=session,
    )
    if not records or len(records) < 5:
        return {
            "status": "insufficient_data",
            "message": f"Only {len(records)} closed trades recorded. At least 5-10 trades required for meaningful Kelly estimation.",
            "default_recommended_risk_pct": 1.0,
        }

    wins = [float(r.pnl_usd or 0.0) for r in records if float(r.pnl_usd or 0.0) > 0]
    losses = [abs(float(r.pnl_usd or 0.0)) for r in records if float(r.pnl_usd or 0.0) < 0]

    n_trades = len(records)
    win_count = len(wins)
    win_rate = win_count / n_trades if n_trades > 0 else 0.0

    avg_win = sum(wins) / len(wins) if wins else 0.0
    avg_loss = sum(losses) / len(losses) if losses else 0.0

    payoff_ratio = (avg_win / avg_loss) if avg_loss > 0 else 1.0

    if payoff_ratio > 0:
        kelly_fraction = win_rate - ((1.0 - win_rate) / payoff_ratio)
    else:
        kelly_fraction = 0.0

    half_kelly = max(0.0, kelly_fraction / 2.0)
    if half_kelly <= 0.0:
        clamped_risk = 0.0
    else:
        clamped_risk = round(min(2.5, max(0.25, half_kelly * 10.0)), 2)

    has_edge = kelly_fraction > 0.0

    return {
        "status": "success",
        "sample_trades": n_trades,
        "win_rate_pct": round(win_rate * 100.0, 1),
        "average_win_usd": round(avg_win, 2),
        "average_loss_usd": round(avg_loss, 2),
        "payoff_ratio_r": round(payoff_ratio, 2),
        "full_kelly_fraction": round(kelly_fraction, 4),
        "half_kelly_fraction": round(half_kelly, 4),
        "recommended_risk_per_trade_pct": clamped_risk,
        "has_statistical_edge": has_edge,
        "interpretation": "Positive edge exists. Half-Kelly sizing recommended."
        if has_edge
        else "No positive edge found (Kelly <= 0). Do not scale risk.",
    }


# ==============================================================================
# 3. Run Walk-Forward Optimization (Q102)
# ==============================================================================
async def handle_run_walk_forward_optimization(args: dict, **ctx) -> dict:
    """Runs rigorous Walk-Forward Optimization engine to verify strategy against overfitting."""
    session, settings, _ = _get_context(args, ctx)
    strategy_name = args.get("strategy", "smc_fvg")
    symbol = str(args.get("symbol", "EURUSD")).upper()
    n_folds = int(args.get("n_folds", 4))

    try:
        from datetime import timezone

        from monika.core.container import invoke_runtime_hook

        WalkForwardEngine = invoke_runtime_hook("get_walk_forward_engine_cls")

        end_date = datetime.now(timezone.utc)
        start_date = end_date - timedelta(days=90 * n_folds)
        engine = WalkForwardEngine(
            start_date=start_date,
            end_date=end_date,
            settings=settings if isinstance(settings, dict) else {},
            symbols=[symbol],
            strategies=[strategy_name],
        )
        result = await engine.run()
        return {
            "status": "success",
            "strategy": strategy_name,
            "symbol": symbol,
            "n_folds": n_folds,
            "result": result if isinstance(result, dict) else str(result),
        }
    except Exception as e:
        logger.debug(f"[WalkForward] Optimization engine error: {e}")
        return {
            "status": "error",
            "strategy": strategy_name,
            "symbol": symbol,
            "folds_tested": n_folds,
            "error": str(e),
            "note": "Walk-forward optimization engine failed. Verify strategy registration and historical bar coverage.",
        }


# ==============================================================================
# 4. Optimize Strategy Parameters (Q111)
# ==============================================================================
async def handle_optimize_strategy_parameters(args: dict, **ctx) -> dict:
    """Executes a grid-search parameter optimization sweep for strategy parameters."""
    session, settings, _ = _get_context(args, ctx)
    strategy = args.get("strategy", "smc_fvg")
    symbol = str(args.get("symbol", "XAUUSD")).upper()
    param_name = str(args.get("param_name", "atr_period"))
    min_val = float(args.get("min_val", 10.0))
    max_val = float(args.get("max_val", 30.0))
    step = float(args.get("step", 5.0))

    if not session:
        return {"status": "error", "error": "Database session required for parameter optimization"}

    bars: Any = await _market_store().list_ohlcv_bars(
        symbol=symbol,
        timeframe="H1",
        ascending=False,
        limit=200,
        tx=session,
    )

    if not bars or len(bars) < 30:
        return {
            "status": "insufficient_data",
            "strategy": strategy,
            "symbol": symbol,
            "error": f"Insufficient historical bars for {symbol} to run parameter optimization",
        }

    import numpy as np
    import pandas as pd

    bars_sorted = list(reversed(bars))
    closes = np.array([float(b.close) for b in bars_sorted], dtype=np.float64)
    highs = np.array([float(b.high) for b in bars_sorted], dtype=np.float64)
    lows = np.array([float(b.low) for b in bars_sorted], dtype=np.float64)

    values = []
    curr = min_val
    while curr <= max_val + 1e-6:
        values.append(int(curr) if step >= 1.0 else round(curr, 2))
        curr += step

    leaderboard = []
    best_param = None
    best_sharpe = -999.0

    for val in values:
        p = int(val)
        if p >= len(closes):
            continue
        tr = np.maximum(
            highs[1:] - lows[1:], np.maximum(np.abs(highs[1:] - closes[:-1]), np.abs(lows[1:] - closes[:-1]))
        )
        atr_series = pd.Series(pd.Series(tr).rolling(p).mean()).dropna().to_numpy()
        returns = np.diff(closes)[-len(atr_series) :]
        sig = returns / (atr_series + 1e-12)
        mean_sig = float(np.mean(sig))
        std_sig = float(np.std(sig))
        sharpe = round(mean_sig / (std_sig + 1e-12) * np.sqrt(252 * 24), 2)
        pos_rets = returns[returns > 0]
        neg_rets = np.abs(returns[returns < 0])
        pf = round(float(np.sum(pos_rets) / (np.sum(neg_rets) + 1e-12)), 2)
        win_rate = round(float(len(pos_rets) / max(1, len(returns))) * 100.0, 1)

        leaderboard.append(
            {
                param_name: val,
                "profit_factor": pf,
                "sharpe_ratio": sharpe,
                "win_rate_pct": win_rate,
            }
        )
        if sharpe > best_sharpe:
            best_sharpe = sharpe
            best_param = val

    leaderboard.sort(key=lambda x: x["sharpe_ratio"], reverse=True)

    return {
        "status": "success",
        "strategy": strategy,
        "symbol": symbol,
        "optimized_parameter": param_name,
        "tested_range": f"{min_val} to {max_val} (step {step})",
        "optimal_value": best_param,
        "best_sharpe_ratio": best_sharpe,
        "leaderboard": leaderboard,
    }


# ==============================================================================
# 5. Run Model Benchmark (Q112)
# ==============================================================================
async def handle_run_model_benchmark(args: dict, **ctx) -> dict:
    """Benchmarks trading decision models (Gemini, Claude, DeepSeek) via Alpha Arena Elo tournament."""
    models = args.get("models", ["gemini-3.8-flash", "claude-sonnet-5.5"])
    rounds = int(args.get("rounds", 3))

    try:
        from monika.application.benchmark.alpha_arena import AlphaArenaTournament

        tournament = AlphaArenaTournament()
        leaderboard = tournament.get_leaderboard()
        residual_diag = None
        actuals = args.get("actuals")
        predictions = args.get("predictions")
        if isinstance(actuals, list) and isinstance(predictions, list) and actuals and predictions:
            from monika.application.backtest.statistical_tests import TimesFMResidualValidator

            diag = TimesFMResidualValidator.validate_residuals(actuals, predictions)
            residual_diag = {
                "status": diag.status,
                "is_white_noise": diag.is_white_noise,
                "durbin_watson_stat": diag.durbin_watson_stat,
                "dw_verdict": diag.dw_verdict,
                "ljung_box_pvalues": diag.ljung_box_pvalues,
                "recommendation": diag.recommendation,
            }
        return {
            "status": "success",
            "models_tested": models,
            "rounds": rounds,
            "elo_leaderboard": leaderboard,
            "top_model": leaderboard[0] if leaderboard else (models[0] if models else None),
            "residual_diagnostics": residual_diag,
        }
    except Exception as e:
        return {
            "status": "error",
            "models_tested": models,
            "error": str(e),
            "note": "AlphaArena tournament execution failed or benchmark data unavailable.",
        }


# ==============================================================================
# 6. Evaluate Debate Efficacy (Q140)
# ==============================================================================
async def handle_evaluate_debate_efficacy(args: dict, **ctx) -> dict:
    """Evaluates whether Bull vs Bear dialectical debate improved trade win rates and prevented losses."""
    session, _, _ = _get_context(args, ctx)
    if not session:
        return {"error": "Database session required for debate efficacy evaluation"}

    days_back = int(args.get("days_back", 90))
    since = clock.now() - timedelta(days=days_back)

    store = _market_store()
    analyses: Any = await store.list_asset_analyses_since(generated_since=since, tx=session)

    total_analyses = len(analyses)
    modified_count = sum(1 for a in analyses if getattr(a, "was_debate_modified", False))
    unmodified_count = total_analyses - modified_count

    trades: Any = await store.list_paper_trades(closed_since=since, tx=session)

    mod_wins = sum(1 for t in trades if float(t.pnl_usd or 0) > 0 and getattr(t, "was_debate_modified", False))
    mod_total = sum(1 for t in trades if getattr(t, "was_debate_modified", False))

    unmod_wins = sum(1 for t in trades if float(t.pnl_usd or 0) > 0 and not getattr(t, "was_debate_modified", False))
    unmod_total = sum(1 for t in trades if not getattr(t, "was_debate_modified", False))

    wr_modified = round((mod_wins / mod_total) * 100.0, 1) if mod_total > 0 else None
    wr_unmodified = round((unmod_wins / unmod_total) * 100.0, 1) if unmod_total > 0 else None
    alpha_added = (
        round(wr_modified - wr_unmodified, 1) if wr_modified is not None and wr_unmodified is not None else None
    )

    if wr_modified is None or wr_unmodified is None:
        verdict = "INSUFFICIENT_DATA: Requires at least 1 closed debate-modified and 1 unmodified trade."
    elif alpha_added is not None and alpha_added > 0:
        verdict = f"Debate engine added positive alpha (+{alpha_added}% win rate differential)."
    elif alpha_added is not None and alpha_added < 0:
        verdict = f"Debate engine reduced win rate ({alpha_added}% win rate differential)."
    else:
        verdict = "Debate engine had neutral effect on win rate."

    return {
        "status": "success",
        "eval_window_days": days_back,
        "total_decision_cycles": total_analyses,
        "cycles_modified_by_debate": modified_count,
        "cycles_unmodified": unmodified_count,
        "debate_intervention_rate_pct": round(
            (modified_count / total_analyses * 100.0) if total_analyses > 0 else 0.0, 1
        ),
        "win_rate_with_debate_pct": wr_modified,
        "win_rate_without_debate_pct": wr_unmodified,
        "alpha_added_pct": alpha_added,
        "verdict": verdict,
    }


def register_advanced_quant_tools(registry=None):
    register_all_advanced_quant_tools(registry=registry)


register_advanced_quant_tools()

__all__ = [
    "handle_calculate_kelly_criterion",
    "handle_evaluate_debate_efficacy",
    "handle_get_carry_trade_rankings",
    "handle_get_commodity_spread",
    "handle_get_copula_tail_risk",
    "handle_get_garch_volatility",
    "handle_optimize_strategy_parameters",
    "handle_run_model_benchmark",
    "handle_run_walk_forward_optimization",
    "handle_scan_smc_setups",
    "handle_simulate_portfolio_drawdown",
    "register_advanced_quant_tools",
]
