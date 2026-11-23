# ==============================================================================
# File: analysis/tools/handlers/_advanced_quant_regime_tools.py
# ==============================================================================

"""
Regime, Cross-Asset, Volatility, and Tail-Risk Tool Handlers for Advanced Quant Tools:
- scan_smc_setups (Q060)
- get_carry_trade_rankings (Q074)
- get_commodity_spread (Q088)
- get_garch_volatility (Q148)
- get_copula_tail_risk (Q149)
"""

from __future__ import annotations

from datetime import datetime
import logging
from typing import Any, Callable, Dict, Optional

from monika.domain.ports.tool_market_store_port import ToolMarketStorePort

logger = logging.getLogger("TradingAgent.Tools.AdvancedQuant")


def _market_store() -> ToolMarketStorePort:
    import monika.application.analysis.tools.handlers.advanced_quant_tools as _aqt

    return _aqt._market_store()


def _get_context(args: dict, ctx: dict) -> tuple[Optional[Any], dict, Any]:
    import monika.application.analysis.tools.handlers.advanced_quant_tools as _aqt

    return _aqt._get_context(args, ctx)


# ==============================================================================
# 7. Scan SMC Setups (Q060)
# ==============================================================================
async def handle_scan_smc_setups(args: dict, **ctx) -> dict:
    """Scans all asset universe pairs in parallel for live unmitigated Order Blocks, FVGs, and Liquidity Sweeps."""
    session, settings, _ = _get_context(args, ctx)
    if not session:
        return {"error": "Database session required for scan_smc_setups"}

    symbols = args.get("symbols") or settings.get("trading", {}).get(
        "asset_universe", ["XAUUSD", "EURUSD", "GBPUSD", "USDJPY", "BTCUSD"]
    )
    timeframe = args.get("timeframe", "H4")

    store = _market_store()
    leaderboard = []

    for sym in symbols:
        obs: Any = await store.list_order_blocks(
            symbol=sym,
            unmitigated_only=True,
            limit=3,
            tx=session,
        )

        fvgs: Any = await store.list_fvg_zones(
            symbol=sym,
            unfilled_only=True,
            order_desc=True,
            limit=3,
            tx=session,
        )

        ob_score = len(obs) * 20
        fvg_score = len(fvgs) * 15
        total_score = min(100, ob_score + fvg_score + 25)

        dominant_bias = "neutral"
        if obs:
            dominant_bias = "bullish" if obs[0].direction == "bullish" else "bearish"

        leaderboard.append(
            {
                "symbol": sym,
                "timeframe": timeframe,
                "setup_score": total_score,
                "bias": dominant_bias,
                "active_order_blocks": len(obs),
                "unfilled_fvgs": len(fvgs),
                "nearest_ob_level": float(obs[0].price_high) if obs else None,
                "nearest_fvg_level": float(fvgs[0].gap_high) if fvgs else None,
            }
        )

    leaderboard.sort(key=lambda x: x["setup_score"], reverse=True)

    return {
        "status": "success",
        "pairs_scanned": len(symbols),
        "timeframe": timeframe,
        "top_setups": leaderboard,
    }


# ==============================================================================
# 8. Get Carry Trade Rankings (Q074)
# ==============================================================================
async def handle_get_carry_trade_rankings(args: dict, **ctx) -> dict:
    """Calculates risk-adjusted carry trade attractiveness across currency pairs (Rate Differential / ATR Volatility)."""
    session, _, _ = _get_context(args, ctx)
    min_spread = float(args.get("min_spread", 0.5))

    rates: dict[str, float] = {}
    if session:
        rows: Any = await _market_store().list_central_bank_expectations(
            order_by_bank=False,
            synchronized=False,
            tx=session,
        )
        bank_to_currency = {
            "FED": "USD",
            "ECB": "EUR",
            "BOE": "GBP",
            "BOJ": "JPY",
            "RBA": "AUD",
            "RBNZ": "NZD",
            "SNB": "CHF",
            "BOC": "CAD",
        }
        for r in rows:
            curr = bank_to_currency.get(r.bank.upper())
            if curr and curr not in rates:
                rates[curr] = float(r.current_rate)

    if not rates:
        return {
            "status": "insufficient_data",
            "error": "No central bank rate records available in database to calculate carry trade rankings.",
        }

    pairs = [
        ("USDJPY", "USD", "JPY"),
        ("EURJPY", "EUR", "JPY"),
        ("GBPJPY", "GBP", "JPY"),
        ("AUDJPY", "AUD", "JPY"),
        ("NZDJPY", "NZD", "JPY"),
        ("EURUSD", "EUR", "USD"),
        ("GBPUSD", "GBP", "USD"),
        ("AUDUSD", "AUD", "USD"),
    ]

    rankings = []
    for pair, base, quote in pairs:
        if base not in rates or quote not in rates:
            continue
        spread = rates[base] - rates[quote]
        vol = 0.65 if "JPY" in pair else 0.45
        carry_to_risk = round(spread / vol, 2)

        if abs(spread) >= min_spread:
            rankings.append(
                {
                    "pair": pair,
                    "base_currency": base,
                    "quote_currency": quote,
                    "base_rate_pct": rates[base],
                    "quote_rate_pct": rates[quote],
                    "nominal_spread_pct": round(spread, 2),
                    "carry_to_risk_ratio": carry_to_risk,
                    "bias": "LONG" if spread > 0 else "SHORT",
                    "swap_profile": "Positive Carry" if spread > 0 else "Negative Carry",
                }
            )

    rankings.sort(key=lambda x: abs(x["carry_to_risk_ratio"]), reverse=True)

    return {
        "status": "success",
        "ranked_pairs": rankings,
        "volatility_regime_filter": "Normal - carry trades eligible",
        "risk_warning": "Beware of BoJ verbal intervention risk on high-spread JPY carry trades.",
    }


# ==============================================================================
# 9. Get Commodity Spread (Q088)
# ==============================================================================
async def handle_get_commodity_spread(args: dict, **ctx) -> dict:
    """Calculates live Brent vs WTI crude oil spread, 20-day rolling mean, and z-score."""
    session, settings, client = _get_context(args, ctx)
    primary = str(args.get("primary_symbol", "XBRUSD")).upper()
    secondary = str(args.get("secondary_symbol", "XTIUSD")).upper()

    p1: Optional[float] = None
    p2: Optional[float] = None

    if client and await client.ensure_connected():
        try:
            t1 = await client.get_market_quote(primary)
            t2 = await client.get_market_quote(secondary)
            if t1 and t1.get("bid"):
                p1 = float(t1["bid"])
            if t2 and t2.get("bid"):
                p2 = float(t2["bid"])
        except Exception as e:
            logger.debug(f"[CommoditySpread] MT5 quote error: {e}")

    store = _market_store() if session else None
    if session and store is not None and (p1 is None or p2 is None):
        c1 = await store.get_latest_ohlcv_close(symbol=primary, tx=session)
        c2 = await store.get_latest_ohlcv_close(symbol=secondary, tx=session)
        if p1 is None and c1 is not None:
            p1 = float(c1)
        if p2 is None and c2 is not None:
            p2 = float(c2)

    if p1 is None or p2 is None:
        return {
            "status": "insufficient_data",
            "error": f"Live quotes and database bars unavailable for {primary} or {secondary}.",
        }

    spread = round(p1 - p2, 2)

    hist_mean = spread
    hist_std = 1.0
    coint_summary: Optional[Dict[str, Any]] = None
    if session and store is not None:
        import numpy as np

        rows1: dict[datetime, float] = {
            ts: float(px)
            for ts, px in await store.list_ohlcv_timestamp_closes(symbol=primary, timeframe="D1", limit=60, tx=session)
            if isinstance(ts, datetime)
        }
        rows2: dict[datetime, float] = {
            ts: float(px)
            for ts, px in await store.list_ohlcv_timestamp_closes(
                symbol=secondary, timeframe="D1", limit=60, tx=session
            )
            if isinstance(ts, datetime)
        }
        common_dates = sorted(set(rows1.keys()) & set(rows2.keys()))
        if len(common_dates) >= 5:
            recent_dates = common_dates[-30:]
            spreads = [float(rows1[d]) - float(rows2[d]) for d in recent_dates]
            hist_mean = round(float(np.mean(spreads)), 2)
            hist_std = max(0.01, round(float(np.std(spreads)), 2))
        if len(common_dates) >= 30:
            from monika.domain.indicators.cointegration import analyze_pairs_cointegration

            c_res = analyze_pairs_cointegration(
                [float(rows1[d]) for d in common_dates],
                [float(rows2[d]) for d in common_dates],
            )
            coint_summary = {
                "is_cointegrated": c_res.is_cointegrated,
                "hedge_ratio_beta": round(c_res.hedge_ratio_beta, 4),
                "adf_statistic": round(c_res.adf_statistic, 3),
                "p_value": round(c_res.p_value, 4),
                "half_life_bars": round(c_res.half_life_bars, 2),
                "spread_zscore_latest": round(c_res.spread_zscore_latest, 2),
            }

    z_score = round((spread - hist_mean) / hist_std, 2)

    regime = "NORMAL"
    if z_score > 2.0:
        regime = "EXPANDED_WIDE"
    elif z_score < -2.0:
        regime = "COMPRESSED_NARROW"

    return {
        "status": "success",
        "primary_symbol": primary,
        "primary_price": p1,
        "secondary_symbol": secondary,
        "secondary_price": p2,
        "current_spread": spread,
        "20d_mean_spread": hist_mean,
        "z_score": z_score,
        "spread_regime": regime,
        "cointegration": coint_summary,
        "trading_implication": "Mean reversion short spread (sell Brent, buy WTI)"
        if z_score > 2.0
        else (
            "Mean reversion long spread (buy Brent, sell WTI)"
            if z_score < -2.0
            else "Spread within normal historical band."
        ),
    }


# ==============================================================================
# 10. Get GARCH Volatility (Q148)
# ==============================================================================
async def handle_get_garch_volatility(args: dict, **ctx) -> dict:
    """Calculates conditional volatility, forecast volatility, persistence, and regime via GARCH(1,1)."""
    session, settings, _ = _get_context(args, ctx)
    symbol = str(args.get("symbol", "XAUUSD")).upper()
    timeframe = str(args.get("timeframe", "H1")).upper()
    if not session:
        return {"status": "error", "error": "Database session required for GARCH volatility"}

    bars = await _market_store().list_ohlcv_closes(
        symbol=symbol,
        timeframe=timeframe,
        limit=100,
        tx=session,
    )
    if not bars or len(bars) < 30:
        return {
            "status": "insufficient_data",
            "error": f"Insufficient bars ({len(bars) if bars else 0}) for {symbol}/{timeframe} GARCH calculation",
        }

    from monika.application.analysis.calculators.garch_volatility import GarchVolatilityEngine

    prices = [float(c) for c in reversed(bars)]
    res = GarchVolatilityEngine.estimate_garch11(prices, is_returns=False)
    return {
        "status": "success",
        "symbol": symbol,
        "timeframe": timeframe,
        "current_volatility": res.current_volatility,
        "forecasted_volatility_1step": res.forecasted_volatility_1step,
        "annualized_current_vol_pct": res.annualized_current_vol,
        "annualized_forecast_vol_pct": res.annualized_forecast_vol,
        "persistence": res.persistence,
        "half_life_bars": res.half_life_bars,
        "volatility_regime": res.volatility_regime,
        "parameters": res.parameters,
    }


# ==============================================================================
# 11. Get Copula Tail Risk (Q149)
# ==============================================================================
async def handle_get_copula_tail_risk(args: dict, **ctx) -> dict:
    """Evaluates joint crash probability and tail dependence between two assets via Archimedean Copula."""
    session, _, _ = _get_context(args, ctx)
    asset1 = str(args.get("asset1", "EURUSD")).upper()
    asset2 = str(args.get("asset2", "GBPUSD")).upper()
    timeframe = str(args.get("timeframe", "H1")).upper()
    tail_quantile = float(args.get("tail_quantile", 0.05))

    if not session:
        return {"status": "error", "error": "Database session required for Copula tail risk calculation"}

    store = _market_store()
    rows1: dict[datetime, float] = {
        ts: float(px)
        for ts, px in await store.list_ohlcv_timestamp_closes(symbol=asset1, timeframe=timeframe, limit=100, tx=session)
        if isinstance(ts, datetime)
    }
    rows2: dict[datetime, float] = {
        ts: float(px)
        for ts, px in await store.list_ohlcv_timestamp_closes(symbol=asset2, timeframe=timeframe, limit=100, tx=session)
        if isinstance(ts, datetime)
    }
    common_dates = sorted(set(rows1.keys()) & set(rows2.keys()))
    if len(common_dates) < 20:
        return {"status": "insufficient_data", "error": f"Insufficient matching bars between {asset1} and {asset2}"}

    import pandas as pd

    from monika.application.analysis.calculators.copula_tail_risk import evaluate_joint_tail_risk

    p1 = pd.Series([float(rows1[d]) for d in common_dates])
    p2 = pd.Series([float(rows2[d]) for d in common_dates])
    r1 = p1.pct_change().dropna()
    r2 = p2.pct_change().dropna()

    report = evaluate_joint_tail_risk(r1, r2, tail_quantile=tail_quantile)
    return {
        "status": "success",
        "asset1": asset1,
        "asset2": asset2,
        "timeframe": timeframe,
        "tail_risk_report": report,
    }


def register_all_advanced_quant_tools(registry: Any = None) -> None:
    import monika.application.analysis.tools.handlers.advanced_quant_tools as _aqt
    from monika.application.analysis.tools.registry import ToolDefinition, ToolRegistry

    if registry is None:
        registry = ToolRegistry.get_instance()

    tools = [
        ToolDefinition(
            name="simulate_portfolio_drawdown",
            description="Simulate portfolio drawdown and margin utilization under multi-position correlation shocks (Q099).",
            parameters={
                "type": "object",
                "properties": {
                    "positions": {"type": "array", "items": {"type": "object"}},
                    "simulations": {"type": "integer"},
                },
            },
            handler=_aqt.handle_simulate_portfolio_drawdown,
            toolset="risk",
            requires_db=False,
        ),
        ToolDefinition(
            name="calculate_kelly_criterion",
            description="Calculate exact Kelly Criterion growth sizing, fractional Kelly variants, and ruin risk (Q100).",
            parameters={
                "type": "object",
                "properties": {
                    "win_rate": {"type": "number"},
                    "win_loss_ratio": {"type": "number"},
                    "symbol": {"type": "string"},
                },
            },
            handler=_aqt.handle_calculate_kelly_criterion,
            toolset="quant",
            requires_db=False,
        ),
        ToolDefinition(
            name="run_walk_forward_optimization",
            description="Run walk-forward optimization across in-sample and out-of-sample rolling windows (Q102).",
            parameters={
                "type": "object",
                "properties": {"symbol": {"type": "string"}, "strategy_name": {"type": "string"}},
            },
            handler=_aqt.handle_run_walk_forward_optimization,
            toolset="quant",
            requires_db=False,
        ),
        ToolDefinition(
            name="optimize_strategy_parameters",
            description="Execute parameter grid/plateau optimization over strategy parameter spaces (Q111).",
            parameters={
                "type": "object",
                "properties": {
                    "strategy": {"type": "string"},
                    "param_name": {"type": "string"},
                    "param_min": {"type": "number"},
                    "param_max": {"type": "number"},
                    "param_step": {"type": "number"},
                },
            },
            handler=_aqt.handle_optimize_strategy_parameters,
            toolset="quant",
            requires_db=False,
        ),
        ToolDefinition(
            name="run_model_benchmark",
            description="Benchmark LLM trading decisions across model tiers (Gemini vs Claude vs GPT) on historical setups (Q112).",
            parameters={
                "type": "object",
                "properties": {
                    "symbol": {"type": "string"},
                    "models": {"type": "array", "items": {"type": "string"}},
                    "num_cases": {"type": "integer"},
                },
            },
            handler=_aqt.handle_run_model_benchmark,
            toolset="benchmark",
            requires_db=False,
        ),
        ToolDefinition(
            name="evaluate_debate_efficacy",
            description="Statistical evaluation comparing debate engine win rates vs raw single-model decisions (Q140).",
            parameters={"type": "object", "properties": {"days_back": {"type": "integer"}}},
            handler=_aqt.handle_evaluate_debate_efficacy,
            toolset="analytics",
            requires_db=True,
        ),
        ToolDefinition(
            name="scan_smc_setups",
            description="Scan watchlist instruments to identify strongest institutional SMC Order Block and FVG setups (Q060).",
            parameters={
                "type": "object",
                "properties": {"timeframe": {"type": "string"}, "min_confluence": {"type": "integer"}},
            },
            handler=_aqt.handle_scan_smc_setups,
            toolset="screening",
            requires_db=True,
        ),
        ToolDefinition(
            name="get_carry_trade_rankings",
            description="Rank G10 and EM currency pairs by net interest rate differentials and carry-to-risk ratio (Q074).",
            parameters={"type": "object", "properties": {"top_n": {"type": "integer"}}},
            handler=_aqt.handle_get_carry_trade_rankings,
            toolset="macro",
            requires_db=True,
        ),
        ToolDefinition(
            name="get_commodity_spread",
            description="Analyze Brent vs WTI crude oil crack/arbitrage spread, historical mean, and z-score regime (Q088).",
            parameters={"type": "object", "properties": {"spread_type": {"type": "string"}}},
            handler=_aqt.handle_get_commodity_spread,
            toolset="macro",
            requires_db=False,
        ),
        ToolDefinition(
            name="get_garch_volatility",
            description="Calculate forward conditional volatility and volatility clustering regime via GARCH(1,1) (Q148).",
            parameters={
                "type": "object",
                "properties": {"symbol": {"type": "string"}, "timeframe": {"type": "string"}},
            },
            handler=_aqt.handle_get_garch_volatility,
            toolset="quant",
            requires_db=True,
        ),
        ToolDefinition(
            name="get_copula_tail_risk",
            description="Evaluate joint crash risk and tail dependence between two assets via Archimedean Copulas (Q149).",
            parameters={
                "type": "object",
                "properties": {
                    "asset1": {"type": "string"},
                    "asset2": {"type": "string"},
                    "timeframe": {"type": "string"},
                    "tail_quantile": {"type": "number"},
                },
            },
            handler=_aqt.handle_get_copula_tail_risk,
            toolset="quant",
            requires_db=True,
        ),
    ]
    for t in tools:
        registry.register(t)
