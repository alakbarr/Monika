# ==============================================================================
# File: analysis/tools/handlers/market_data/charts.py
# ==============================================================================

"""
Candlestick charts, SMC chart plotting, and equity curve visualizations.
"""

from __future__ import annotations

import base64
from datetime import timedelta
from typing import Any

import monika.core.primitives.clock as clock
from monika.application.analysis.tools.handlers.market_data_handlers.base import _get_session_and_symbol, logger
from monika.domain.ports.tool_market_store_port import ToolMarketStorePort


def _market_store() -> ToolMarketStorePort:
    from monika.application.bootstrap import resolve_port

    return resolve_port("tool_market_store", ToolMarketStorePort)


async def handle_get_chart(args: dict, **ctx) -> dict:
    session, symbol, settings = _get_session_and_symbol(args, ctx)
    if not symbol:
        tr_cfg = (settings or {}).get("trading", {}) if isinstance(settings, dict) else {}
        watchlist = tr_cfg.get("asset_universe") or tr_cfg.get("symbols") or tr_cfg.get("watchlist") or ["XAUUSD"]
        symbol = watchlist[0] if watchlist else "XAUUSD"

    timeframe = args.get("timeframe", "H4")
    limit = min(max(args.get("candles", 80), 20), 200)

    rows: Any = []
    warmup_limit = max(limit, 280)
    if session:
        rows = await _market_store().list_ohlcv_bars(
            symbol=symbol,
            timeframe=timeframe,
            until=clock.now(),
            ascending=False,
            limit=warmup_limit,
            tx=session,
        )

    ema_warmup_data: list[dict[str, Any]] = []
    ohlcv_data: list[dict[str, Any]] = []
    if rows and len(rows) >= 5:
        rows = list(reversed(rows))
        ema_warmup_data = [
            {
                "timestamp": r.timestamp,
                "open": r.open,
                "high": r.high,
                "low": r.low,
                "close": r.close,
                "volume": r.volume or 0,
            }
            for r in rows
        ]
        ohlcv_data = ema_warmup_data[-limit:]
    else:
        try:
            from monika.application.services.market_data_service import MarketDataService

            bars = await MarketDataService.ensure_bars(symbol=symbol, timeframe=timeframe, count=limit, session=session)
            if bars and len(bars) >= 5:
                import dateutil.parser as dparser

                for b in bars:
                    ts = b.get("time")
                    if isinstance(ts, str):
                        try:
                            ts = dparser.parse(ts)
                        except Exception:
                            ts = clock.now()
                    ohlcv_data.append(
                        {
                            "timestamp": ts,
                            "open": float(b.get("open", 0.0)),
                            "high": float(b.get("high", 0.0)),
                            "low": float(b.get("low", 0.0)),
                            "close": float(b.get("close", 0.0)),
                            "volume": float(b.get("volume", 0.0)),
                        }
                    )
                ema_warmup_data = ohlcv_data
        except Exception as bar_err:
            logger.debug(f"[handle_get_chart] ensure_bars fallback error: {bar_err}")

    if not ohlcv_data or len(ohlcv_data) < 5:
        return {"error": f"Insufficient price history data for {symbol} {timeframe} to generate chart"}

    try:
        include_smc = args.get("smc", True)
        chart_buf = None
        fvg_list: list[dict[str, Any]] = []
        ob_list: list[dict[str, Any]] = []
        swings_list: list[dict[str, Any]] = []
        sb_list: list[dict[str, Any]] = []
        if include_smc and session is not None:
            try:
                from monika.application.analytics.chart_generator import generate_smc_candlestick_chart

                store = _market_store()
                fvg_rows: Any = await store.list_fvg_zones(
                    symbol=symbol,
                    timeframe=timeframe,
                    unfilled_only=True,
                    order_desc=True,
                    limit=10,
                    tx=session,
                )
                fvg_list = [
                    {
                        "top": float(getattr(f, "gap_high", getattr(f, "top", 0.0))),
                        "bottom": float(getattr(f, "gap_low", getattr(f, "bottom", 0.0))),
                        "direction": getattr(f, "direction", getattr(f, "type", "bullish")),
                        "type": getattr(f, "direction", getattr(f, "type", "bullish")),
                        "formed_at": getattr(f, "formed_at", getattr(f, "created_at", None)),
                    }
                    for f in fvg_rows
                ]
                try:
                    ob_rows: Any = await store.list_order_blocks(
                        symbol=symbol,
                        timeframe=timeframe,
                        unmitigated_only=True,
                        limit=10,
                        tx=session,
                    )
                    ob_list = [
                        {
                            "high": float(getattr(o, "price_high", getattr(o, "high", 0.0))),
                            "low": float(getattr(o, "price_low", getattr(o, "low", 0.0))),
                            "direction": getattr(o, "direction", getattr(o, "type", "bullish")),
                            "formed_at": getattr(o, "formed_at", getattr(o, "created_at", None)),
                        }
                        for o in ob_rows
                    ]
                except Exception as ob_err:
                    logger.debug(f"[handle_get_chart] OB lookup skipped: {ob_err}")
                try:
                    swing_rows: Any = await store.list_swing_points(
                        symbol=symbol,
                        timeframe=timeframe,
                        limit=20,
                        tx=session,
                    )
                    swings_list = [
                        {
                            "price": float(s.price),
                            "type": s.type,
                            "timestamp": getattr(s, "timestamp", getattr(s, "time", None)),
                            "time": getattr(s, "timestamp", getattr(s, "time", None)),
                        }
                        for s in swing_rows
                    ]
                except Exception as sw_err:
                    logger.debug(f"[handle_get_chart] Swing lookup skipped: {sw_err}")
                try:
                    sb_rows: Any = await store.list_structure_breaks(
                        symbol=symbol,
                        timeframe=timeframe,
                        limit=6,
                        tx=session,
                    )
                    sb_list = [
                        {
                            "type": getattr(sb, "type", "BOS"),
                            "direction": getattr(sb, "direction", "bullish"),
                            "price": float(getattr(sb, "price", 0.0)),
                            "formed_at": getattr(sb, "formed_at", None),
                        }
                        for sb in sb_rows
                    ]
                except Exception as sb_err:
                    logger.debug(f"[handle_get_chart] StructureBreak lookup skipped: {sb_err}")

                chart_buf, _ = generate_smc_candlestick_chart(
                    ohlcv_data,
                    symbol=symbol,
                    timeframe=timeframe,
                    fvg_list=fvg_list if fvg_list else None,
                    swing_points=swings_list if swings_list else None,
                    order_blocks=ob_list if ob_list else None,
                    structure_breaks=sb_list if sb_list else None,
                    show_ma=(20, 50, 200),
                    ema_warmup_ohlcv=ema_warmup_data,
                    save_to_disk=False,
                )
            except Exception as smc_err:
                logger.debug(f"[handle_get_chart] SMC overlay render fallback: {smc_err}")

        if chart_buf is None:
            from monika.application.analytics.chart_generator import generate_candlestick_chart

            chart_buf = generate_candlestick_chart(
                ohlcv_data,
                symbol=symbol,
                timeframe=timeframe,
                show_volume=True,
                show_ma=(20, 50, 200),
                ema_warmup_ohlcv=ema_warmup_data,
            )

        chart_id = f"chart_{symbol}_{timeframe}_{int(clock.now().timestamp())}"
        executor = ctx.get("executor")
        if executor and hasattr(executor, "_pending_charts"):
            executor._pending_charts[chart_id] = chart_buf

        buf_bytes = (
            chart_buf.getvalue()
            if hasattr(chart_buf, "getvalue")
            else (bytes(chart_buf) if isinstance(chart_buf, (bytes, bytearray)) else b"")
        )
        rendered_manifest = getattr(chart_buf, "manifest", None) or {
            "symbol": symbol,
            "timeframe": timeframe,
            "candles_plotted": len(ohlcv_data),
            "rendered_obs": ob_list,
            "rendered_fvgs": fvg_list,
            "rendered_structure_breaks": sb_list,
        }
        caption = getattr(chart_buf, "caption", "")
        result: dict[str, Any] = {
            "chart_id": chart_id,
            "symbol": symbol,
            "timeframe": timeframe,
            "candles_plotted": len(ohlcv_data),
            "candles_rendered": len(ohlcv_data),
            "rendered_manifest": rendered_manifest,
            "caption": caption,
            "status": "ready",
            "message": f"Candlestick chart for {symbol} ({timeframe}) with {len(ohlcv_data)} candles generated and sent to user.",
        }
        if buf_bytes.startswith(b"\x89PNG"):
            result["image_data_uri"] = f"data:image/png;base64,{base64.b64encode(buf_bytes).decode('ascii')}"
        return result
    except Exception as e:
        logger.error(f"Error generating chart for {symbol} {timeframe}: {e}")
        return {"error": f"Chart generation failed: {e}"}


async def handle_plot_price_chart(args: dict, **ctx) -> dict:
    session, symbol, _ = _get_session_and_symbol(args, ctx)
    if not symbol:
        return {"error": "Missing required parameter 'symbol'"}
    timeframe = str(args.get("timeframe", "H1")).upper()
    candles_count = int(args.get("candles", 80))
    overlay_smc = args.get("overlay_smc", True)

    if not session:
        return {"error": "Database session required for plot_price_chart"}

    store = _market_store()
    warmup_limit = max(candles_count, 280)
    rows: Any = await store.list_ohlcv_bars(
        symbol=symbol,
        timeframe=timeframe,
        ascending=False,
        limit=warmup_limit,
        tx=session,
    )

    ema_warmup_data: list[dict[str, Any]] = []
    ohlcv_data: list[dict[str, Any]] = []
    if rows and len(rows) >= 5:
        ema_warmup_data = [
            {
                "timestamp": r.timestamp,
                "open": r.open,
                "high": r.high,
                "low": r.low,
                "close": r.close,
                "volume": r.volume or 0,
            }
            for r in reversed(rows)
        ]
        ohlcv_data = ema_warmup_data[-candles_count:]
    else:
        try:
            from monika.application.services.market_data_service import MarketDataService

            bars = await MarketDataService.ensure_bars(
                symbol=symbol, timeframe=timeframe, count=candles_count, session=session
            )
            if bars and len(bars) >= 5:
                import dateutil.parser as dparser

                for b in bars:
                    ts = b.get("time")
                    if isinstance(ts, str):
                        try:
                            ts = dparser.parse(ts)
                        except Exception:
                            ts = clock.now()
                    ohlcv_data.append(
                        {
                            "timestamp": ts,
                            "open": float(b.get("open", 0.0)),
                            "high": float(b.get("high", 0.0)),
                            "low": float(b.get("low", 0.0)),
                            "close": float(b.get("close", 0.0)),
                            "volume": float(b.get("volume", 0.0)),
                        }
                    )
                ema_warmup_data = ohlcv_data
        except Exception as bar_err:
            logger.debug(f"[handle_plot_price_chart] ensure_bars fallback error: {bar_err}")

    if not ohlcv_data or len(ohlcv_data) < 5:
        return {"error": f"Insufficient price history for {symbol} ({timeframe})"}

    fvg_list: list[dict[str, Any]] = []
    ob_list: list[dict[str, Any]] = []
    swing_points: list[dict[str, Any]] = []
    sb_list: list[dict[str, Any]] = []
    if overlay_smc:
        try:
            fvgs: Any = await store.list_fvg_zones(
                symbol=symbol,
                timeframe=timeframe,
                unfilled_only=True,
                order_desc=True,
                limit=8,
                tx=session,
            )
            fvg_list = [
                {
                    "top": float(f.gap_high),
                    "bottom": float(f.gap_low),
                    "direction": f.direction,
                    "type": f.direction,
                    "formed_at": getattr(f, "formed_at", None),
                }
                for f in fvgs
            ]
        except Exception as e:
            logger.debug(f"Failed fetching FVGs for chart: {e}")
        try:
            obs: Any = await store.list_order_blocks(
                symbol=symbol,
                timeframe=timeframe,
                unmitigated_only=True,
                limit=8,
                tx=session,
            )
            ob_list = [
                {
                    "high": float(o.price_high),
                    "low": float(o.price_low),
                    "direction": o.direction,
                    "formed_at": getattr(o, "formed_at", None),
                }
                for o in obs
            ]
        except Exception as e:
            logger.debug(f"Failed fetching OBs for chart: {e}")
        try:
            swings: Any = await store.list_swing_points(
                symbol=symbol,
                timeframe=timeframe,
                limit=16,
                tx=session,
            )
            swing_points = [
                {"price": float(s.price), "type": s.type, "timestamp": s.timestamp, "time": s.timestamp} for s in swings
            ]
        except Exception as e:
            logger.debug(f"Failed fetching swings for chart: {e}")
        try:
            sbs: Any = await store.list_structure_breaks(
                symbol=symbol,
                timeframe=timeframe,
                limit=6,
                tx=session,
            )
            sb_list = [
                {
                    "type": getattr(sb, "type", "BOS"),
                    "direction": getattr(sb, "direction", "bullish"),
                    "price": float(getattr(sb, "price", 0.0)),
                    "formed_at": getattr(sb, "formed_at", None),
                }
                for sb in sbs
            ]
        except Exception as e:
            logger.debug(f"Failed fetching structure breaks for chart: {e}")

    from monika.application.analytics.chart_generator import generate_smc_candlestick_chart

    try:
        buf, saved_path = generate_smc_candlestick_chart(
            ohlcv_data,
            symbol=symbol,
            timeframe=timeframe,
            fvg_list=fvg_list,
            swing_points=swing_points,
            order_blocks=ob_list,
            structure_breaks=sb_list,
            show_ma=(20, 50, 200),
            ema_warmup_ohlcv=ema_warmup_data,
            save_to_disk=True,
        )
        chart_id = f"chart_{symbol}_{timeframe}_{int(clock.now().timestamp())}"
        executor = ctx.get("executor")
        if executor and hasattr(executor, "_pending_charts"):
            executor._pending_charts[chart_id] = buf

        buf_bytes = (
            buf.getvalue() if hasattr(buf, "getvalue") else (bytes(buf) if isinstance(buf, (bytes, bytearray)) else b"")
        )
        rendered_manifest = getattr(buf, "manifest", None) or {
            "symbol": symbol,
            "timeframe": timeframe,
            "candles_plotted": len(ohlcv_data),
            "rendered_obs": ob_list,
            "rendered_fvgs": fvg_list,
            "rendered_structure_breaks": sb_list,
        }
        plot_res: dict[str, Any] = {
            "status": "success",
            "chart_id": chart_id,
            "symbol": symbol,
            "timeframe": timeframe,
            "candles_rendered": len(ohlcv_data),
            "file_path": saved_path,
            "fvg_boxes_rendered": len(fvg_list),
            "order_blocks_rendered": len(ob_list),
            "swing_markers_rendered": len(swing_points),
            "rendered_manifest": rendered_manifest,
            "message": f"SMC chart rendered successfully and saved to {saved_path}",
        }
        if buf_bytes.startswith(b"\x89PNG"):
            plot_res["image_data_uri"] = f"data:image/png;base64,{base64.b64encode(buf_bytes).decode('ascii')}"
        return plot_res
    except Exception as e:
        logger.error(f"Error plotting SMC chart for {symbol}: {e}", exc_info=True)
        return {"status": "error", "error": str(e)}


async def handle_plot_equity_curve(args: dict, **ctx) -> dict:
    """Plot and deliver inline PNG equity curve chart with drawdown bands."""
    session, _, _ = _get_session_and_symbol(args, ctx)
    if not session:
        return {"error": "Database session required for plot_equity_curve"}

    days_back = int(args.get("days_back", 90))
    since = clock.now() - timedelta(days=days_back)

    from monika.application.analytics.chart_generator import generate_equity_curve_chart

    store = _market_store()

    # Query closed trades
    records = []
    try:
        trades: Any = await store.list_paper_trades(
            closed_since=since,
            ascending_closed=True,
            tx=session,
        )
        for t in trades:
            pnl = float(getattr(t, "realized_pnl", getattr(t, "pnl_usd", 0.0)) or 0.0)
            records.append(
                {
                    "time": t.closed_at,
                    "pnl": pnl,
                }
            )
    except Exception as e:
        logger.debug(f"PaperTradeRecord query error: {e}")

    if not records:
        try:
            positions: Any = await store.list_closed_positions_since(
                closed_since=since,
                tx=session,
            )
            for p in positions:
                pnl = float(getattr(p, "realized_pnl", getattr(p, "pnl_usd", getattr(p, "pnl", 0.0))) or 0.0)
                records.append(
                    {
                        "time": p.closed_at,
                        "pnl": pnl,
                    }
                )
        except Exception as e:
            logger.debug(f"Position query error: {e}")

    try:
        buf, saved_path = generate_equity_curve_chart(
            records, title="Monika Portfolio Performance & Drawdown", save_to_disk=True
        )
        chart_id = f"equity_curve_{int(clock.now().timestamp())}"
        executor = ctx.get("executor")
        if executor and hasattr(executor, "_pending_charts"):
            executor._pending_charts[chart_id] = buf

        return {
            "status": "success",
            "chart_id": chart_id,
            "trades_counted": len(records),
            "file_path": saved_path,
            "message": f"Equity curve rendered successfully ({len(records)} closed trades) and saved to {saved_path}",
        }
    except Exception as err:
        logger.error(f"Error plotting equity curve: {err}", exc_info=True)
        return {"status": "error", "error": str(err)}
