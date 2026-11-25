import asyncio
import json
import logging
from datetime import datetime, timezone
from typing import Any, Optional

import pandas as pd

import monika.core.primitives.clock as clock
from monika.core.calibration.cot_thresholds import cot_extreme_score
from monika.domain.market.instrument_identity import SYMBOL_TO_COT_MAP, get_cot_code_for_symbol
from monika.domain.ports.analysis_repository import get_analysis_data_port
from monika.domain.ports.macro_data_port import get_macro_data_port

logger = logging.getLogger("TradingAgent.ConfluenceCalculator")

SYMBOL_TO_COT_CODE = dict(SYMBOL_TO_COT_MAP)


from monika.application.analysis.calculators.confluence_priced_in import (
    _get_cot_alignment_value,
    calculate_priced_in_subscores,
)


async def calculate_confluence(
    session: Any,
    symbol: str,
    direction: Optional[str] = None,
    entry_price: Optional[float] = None,
    sl: Optional[float] = None,
    tp: Optional[float] = None,
    settings: Optional[dict] = None,
    as_of: Optional[datetime] = None,
    confluence_factors: Optional[list[str]] = None,
    specialist_biases: Optional[dict] = None,
) -> dict:
    """
    Menghitung confluence score secara deterministik.
    Jika direction/entry_price tidak diberikan (pre-hoc bundler),
    mengembalikan skor potensial untuk BUY dan SELL berdasarkan current price.
    """
    from monika.application.analysis.calculators.daily_range_calculator import compute_daily_range_context

    settings = settings or {}
    as_of = as_of or clock.get_simulated_now() or clock.now()
    risk_cfg = settings.get("trading", {}).get("risk", {})
    min_rr_ratio = float(risk_cfg.get("min_rr_ratio", 1.5))
    intraday_min_sl_atr_mult = float(risk_cfg.get("intraday_min_sl_atr_multiplier", 1.0))
    adr_ctx = await compute_daily_range_context(session, symbol, settings, as_of=as_of)

    # 1. Fetch data with look-ahead bias immunity
    h4_cutoff = as_of
    d1_cutoff = as_of

    # 0. Check in-memory ground-truth MarketSnapshotService first (Zero-DB path)
    snap = None
    if as_of is None or (clock.now() - as_of).total_seconds() < 120:
        try:
            from monika.application.services.market_snapshot_service import MarketSnapshotService

            snap = MarketSnapshotService.get_instance().get_snapshot(symbol, "H4")
        except Exception:
            snap = None

    repo = get_analysis_data_port(session)
    macro = get_macro_data_port(session)

    # ATR (H4)
    atr_val = 0.0
    if snap and snap.indicators and "atr_14" in snap.indicators:
        atr_val = float(snap.indicators["atr_14"])
    else:
        atr_row = await repo.get_latest_indicator(symbol, "H4", "ATR_14", as_of=h4_cutoff) if repo is not None else None
        if atr_row:
            atr_data = atr_row.get("value")
            if isinstance(atr_data, dict):
                atr_val = float(atr_data.get("atr", 0) or atr_data.get("value", 0))
            elif atr_data is not None:
                atr_val = float(atr_data or 0)

    # RSI (H4)
    rsi_val = None
    if snap and snap.indicators and "rsi_14" in snap.indicators:
        rsi_val = float(snap.indicators["rsi_14"])
    else:
        rsi_row = await repo.get_latest_indicator(symbol, "H4", "RSI_14", as_of=h4_cutoff) if repo is not None else None
        if rsi_row:
            try:
                rsi_data = rsi_row.get("value")
                if isinstance(rsi_data, dict):
                    rsi_val = float(rsi_data.get("rsi", rsi_data.get("value", 50.0)))
                elif isinstance(rsi_data, (int, float)):
                    rsi_val = float(rsi_data)
                elif isinstance(rsi_data, str):
                    rsi_val = float(rsi_data.strip())
            except Exception as e:
                logger.debug(f"Confluence RSI sub-calculation skipped: {e}")

    # EMA 20 & EMA 50 (H4/H1) for trend continuation
    ema20_val = None
    if snap and snap.indicators and "ema_20" in snap.indicators:
        ema20_val = float(snap.indicators["ema_20"])
    else:
        ema20_row = (
            await repo.get_latest_indicator(symbol, "H4", "EMA_20", as_of=h4_cutoff) if repo is not None else None
        )
        if ema20_row and ema20_row.get("value") is not None:
            try:
                d = ema20_row["value"]
                if isinstance(d, dict):
                    ema20_val = float(d.get("value", d.get("ema", 0.0)))
                elif isinstance(d, (int, float)):
                    ema20_val = float(d)
                elif isinstance(d, str):
                    ema20_val = float(d.strip())
            except Exception as e:
                logger.debug(f"Confluence EMA20 sub-calculation skipped: {e}")

    ema50_val = None
    if snap and snap.indicators and "ema_50" in snap.indicators:
        ema50_val = float(snap.indicators["ema_50"])
    else:
        ema50_row = (
            await repo.get_latest_indicator(symbol, "H4", "EMA_50", as_of=h4_cutoff) if repo is not None else None
        )
        if ema50_row and ema50_row.get("value") is not None:
            try:
                d = ema50_row["value"]
                if isinstance(d, dict):
                    ema50_val = float(d.get("value", d.get("ema", 0.0)))
                elif isinstance(d, (int, float)):
                    ema50_val = float(d)
                elif isinstance(d, str):
                    ema50_val = float(d.strip())
            except Exception as e:
                logger.debug(f"Confluence EMA50 sub-calculation skipped: {e}")

    # Deterministic OHLCV fallback when TechnicalIndicator rows are absent (e.g. historical backtests)
    if (not atr_val or atr_val <= 0) or rsi_val is None or ema20_val is None or ema50_val is None:
        try:
            from monika.application.analysis.calculators.technical_regime_calculator import (
                compute_ohlcv_indicator_snapshot,
            )

            fb_ind = await compute_ohlcv_indicator_snapshot(session, symbol, "H4", as_of=h4_cutoff)
            if (not atr_val or atr_val <= 0) and fb_ind.get("atr_14"):
                atr_val = float(fb_ind["atr_14"])
            if rsi_val is None and fb_ind.get("rsi_14") is not None:
                rsi_val = float(fb_ind["rsi_14"])
            if ema20_val is None and fb_ind.get("ema_20") is not None:
                ema20_val = float(fb_ind["ema_20"])
            if ema50_val is None and fb_ind.get("ema_50") is not None:
                ema50_val = float(fb_ind["ema_50"])
        except Exception as fb_err:
            logger.debug(f"Confluence OHLCV indicator fallback skipped: {fb_err}")

    # Recent H4 bars for volume expansion & breakout levels
    recent_h4_bars = (
        await repo.get_ohlcv_bars_window(symbol, "H4", as_of=h4_cutoff, limit=20, ascending=False)
        if repo is not None
        else []
    )

    # D1 & H4 Structure
    d1_smc = await repo.get_active_smc_zones(symbol, ["D1"], as_of=d1_cutoff, limit=1) if repo is not None else {}
    h4_smc = await repo.get_active_smc_zones(symbol, ["H4"], as_of=h4_cutoff, limit=1) if repo is not None else {}
    d1_breaks = (d1_smc.get("structure_breaks") or [None])[0]
    h4_breaks = (h4_smc.get("structure_breaks") or [None])[0]

    # FVG & OB (H4 and H1 multi-timeframe SMC zones with D1 fallback)
    smc_h4_h1 = await repo.get_active_smc_zones(symbol, ["H4", "H1"], as_of=as_of, limit=10) if repo is not None else {}
    fvgs = smc_h4_h1.get("fvg_zones", [])
    if not fvgs and repo is not None:
        fvgs = (await repo.get_active_smc_zones(symbol, ["D1"], as_of=as_of, limit=5)).get("fvg_zones", [])

    obs = smc_h4_h1.get("order_blocks", [])
    if not obs and repo is not None:
        obs = (await repo.get_active_smc_zones(symbol, ["D1"], as_of=as_of, limit=5)).get("order_blocks", [])

    # VIX
    vix_row = await macro.get_latest_vix(as_of=as_of.date() if as_of else None) if macro is not None else None

    # Fundamental Brief
    brief = await macro.get_latest_fundamental_brief(as_of=as_of) if macro is not None else None

    # DXY
    dxy = await macro.get_latest_dxy(limit=5, as_of=as_of.date() if as_of else None) if macro is not None else []
    dxy_trend = "unknown"
    if len(dxy) >= 5:
        if dxy[0]["close"] > dxy[4]["close"]:
            dxy_trend = "strengthening"
        else:
            dxy_trend = "weakening"
    # S/R Zones
    sr_zones = await repo.get_sr_zones(symbol, ["H4", "D1"], as_of=(h4_cutoff or as_of)) if repo is not None else []

    # Swing Points for OTE
    recent_swings = (
        await repo.get_swing_points(symbol, timeframe="H4", limit=2, as_of=as_of) if repo is not None else []
    )

    cot_alignment_val = await _get_cot_alignment_value(session, symbol, as_of=as_of)

    from monika.application.analysis.calculators.liquidity_sweep_detector import detect_liquidity_sweep

    sweep_result = await detect_liquidity_sweep(session, symbol, settings or {}, as_of=as_of)

    # Microstructure Order Flow Snapshot (F11)
    of_row = (
        await repo.get_latest_indicator(symbol, None, "ORDER_FLOW_SNAPSHOT", as_of=as_of) if repo is not None else None
    )
    of_data = {}
    if of_row and isinstance(of_row.get("value"), dict):
        of_data = of_row["value"]

    # Quant Strategy Edge Signals
    quant_signals = []
    try:
        from monika.application.analysis.strategies.registry import StrategyRegistry

        quant_signals = await StrategyRegistry.evaluate_all(
            session=session, symbol=symbol, settings=settings, as_of=as_of
        )
    except Exception as q_err:
        logger.debug(f"Confluence quant signals check skipped: {q_err}")

    # Historical Pattern Similarity Cache
    pattern_row = None
    try:
        pattern_row = await repo.get_latest_pattern_screening(symbol, as_of=as_of) if repo is not None else None
    except Exception as pat_err:
        logger.debug(f"Confluence pattern similarity cache check skipped: {pat_err}")

    # Factor 7 Pre-computation: User Chart Workspace alignment
    ws_eval_result = None
    try:
        from monika.application.services.workspace_chart import evaluate_workspace_indicators
        from monika.application.services.workspace_chart.presets import normalize_chart_workspace_config

        workspace_config = normalize_chart_workspace_config(
            await repo.resolve_chart_workspace_config(symbol) if repo is not None else {}
        )
        ws_tf = str(workspace_config.get("timeframe", "H4")).upper()

        ws_rows = (
            await repo.get_ohlcv_bars_window(symbol, ws_tf, as_of=as_of, limit=150, ascending=False)
            if repo is not None
            else []
        )

        if (
            isinstance(ws_rows, list)
            and len(ws_rows) >= 20
            and isinstance(ws_rows[0], dict)
            and isinstance(ws_rows[0].get("close"), (int, float))
        ):
            ws_rows_sorted = sorted(ws_rows, key=lambda r: r.get("timestamp") or clock.now())
            df_ws = pd.DataFrame(
                [
                    {
                        "Date": r["timestamp"],
                        "Open": float(r["open"]),
                        "High": float(r["high"]),
                        "Low": float(r["low"]),
                        "Close": float(r["close"]),
                        "Volume": float(r.get("volume", 0.0) or 0.0),
                    }
                    for r in ws_rows_sorted
                ]
            )
            df_ws.set_index("Date", inplace=True)
            ws_eval_result = await asyncio.to_thread(evaluate_workspace_indicators, df_ws, workspace_config, 50)
    except Exception as ws_e:
        logger.debug(f"User chart workspace confluence alignment skipped: {ws_e}")

    from monika.application.analysis.calculators.confluence_direction_scorer import (
        build_direction_confluence_scorer,
    )

    _compute_for_direction = build_direction_confluence_scorer(
        sweep_result=sweep_result,
        quant_signals=quant_signals,
        rsi_val=rsi_val,
        as_of=as_of,
        h4_breaks=h4_breaks,
        d1_breaks=d1_breaks,
        atr_val=atr_val,
        fvgs=fvgs,
        obs=obs,
        sr_zones=sr_zones,
        recent_swings=recent_swings,
        recent_h4_bars=recent_h4_bars,
        ema20_val=ema20_val,
        ema50_val=ema50_val,
        vix_row=vix_row,
        brief=brief,
        dxy_trend=dxy_trend,
        min_rr_ratio=min_rr_ratio,
        intraday_min_sl_atr_mult=intraday_min_sl_atr_mult,
        risk_cfg=risk_cfg,
        adr_ctx=adr_ctx,
        cot_alignment_val=cot_alignment_val,
        symbol=symbol,
        settings=settings,
        of_data=of_data,
        pattern_row=pattern_row,
        ws_eval_result=ws_eval_result,
        specialist_biases=specialist_biases,
        confluence_factors=confluence_factors,
        is_prehoc=direction is None,
    )

    if direction:
        score, issues, factors = _compute_for_direction(direction, entry_price, sl, tp)
        return {"computed_score": score, "blocking_issues": issues, "factors": factors}
    else:
        # Pre-hoc context, we don't know the exact entry. Use last close price if entry is not provided
        price_to_test = entry_price
        if not price_to_test:
            eff_as_of = as_of or clock.get_simulated_now() or clock.now()
            last_price_row = None
            if repo is not None:
                for tf in ("M15", "H1", "H4", "D1"):
                    bars = await repo.get_ohlcv_bars_window(symbol, tf, as_of=eff_as_of, limit=1, ascending=False)
                    if bars:
                        last_price_row = bars[0]
                        break
            if last_price_row:
                price_to_test = float(last_price_row["close"])

        buy_s, _, buy_f = _compute_for_direction("buy", price_to_test, None, None)
        sell_s, _, sell_f = _compute_for_direction("sell", price_to_test, None, None)
        sep = abs(buy_s - sell_s)
        dom_dir = "buy" if buy_s >= sell_s + 2 else ("sell" if sell_s >= buy_s + 2 else "neutral")

        return {
            "buy_potential_score": buy_s,
            "sell_potential_score": sell_s,
            "directional_separation": sep,
            "dominant_direction": dom_dir,
            "reference_price": price_to_test,
        }


class ConfluenceCalculator:
    """
    Deterministic Confluence Calculator with user chart workspace integration.
    Provides calculate_score() keeping tool execution and ConfluenceVerifier in 100% parity.
    """

    def __init__(self, session: Any, settings: Optional[dict] = None):
        self.session = session
        self.settings = settings or {}

    async def calculate_score(
        self,
        symbol: str,
        direction: Optional[str] = None,
        entry_price: Optional[float] = None,
        sl: Optional[float] = None,
        tp: Optional[float] = None,
        as_of: Optional[datetime] = None,
        confluence_factors: Optional[list[str]] = None,
        specialist_biases: Optional[dict] = None,
    ) -> dict:
        return await calculate_confluence(
            session=self.session,
            symbol=symbol,
            direction=direction,
            entry_price=entry_price,
            sl=sl,
            tp=tp,
            settings=self.settings,
            as_of=as_of,
            confluence_factors=confluence_factors,
            specialist_biases=specialist_biases,
        )
