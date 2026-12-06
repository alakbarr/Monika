# ==============================================================================
# File: application/services/market_workspace_service.py
# ==============================================================================

"""Application facade for Market Data, Technical Indicators, SMC, and Chart Workspace."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timezone
import logging
from typing import Any, Callable, Dict, List, Optional

import numpy as np
import pandas as pd

from monika.application.bootstrap import resolve_port
from monika.application.services.workspace_chart import (
    CHART_WORKSPACE_PRESETS,
    evaluate_workspace_indicators,
    normalize_chart_workspace_config,
)
from monika.domain.ports.service_market_store_port import ServiceMarketStorePort

logger = logging.getLogger("TradingAgent.Application.MarketWorkspaceService")

_TF_DURATION_MAP: dict[str, int] = {
    "M1": 60,
    "M5": 300,
    "M15": 900,
    "M30": 1800,
    "H1": 3600,
    "H4": 14400,
    "D1": 86400,
    "W1": 604800,
    "MN1": 2592000,
}


def _extract_candles_from_df(df: pd.DataFrame) -> list[dict[str, Any]]:
    candles: list[dict[str, Any]] = []
    t_arr = df["time"]
    o_arr = df["open"].to_numpy(dtype=float)
    h_arr = df["high"].to_numpy(dtype=float)
    l_arr = df["low"].to_numpy(dtype=float)
    c_arr = df["close"].to_numpy(dtype=float)
    vol_col = "tick_volume" if "tick_volume" in df.columns else ("volume" if "volume" in df.columns else None)
    v_arr = df[vol_col].to_numpy(dtype=float) if vol_col else np.zeros(len(df), dtype=float)
    for raw_time, o, h, l, c, v in zip(t_arr, o_arr, h_arr, l_arr, c_arr, v_arr):
        t_val = int(raw_time.timestamp()) if hasattr(raw_time, "timestamp") else int(raw_time)
        candles.append(
            {
                "time": t_val,
                "open": float(o),
                "high": float(h),
                "low": float(l),
                "close": float(c),
                "volume": float(v),
            }
        )
    return candles


class MarketWorkspaceService:
    """Unified Market Data, Indicators, SMC, and Chart Workspace Application Service."""

    @staticmethod
    def is_valid_timeframe(tf: str) -> bool:
        return tf.strip().upper() in _TF_DURATION_MAP

    @staticmethod
    def supported_timeframes() -> List[str]:
        return list(_TF_DURATION_MAP.keys())

    @staticmethod
    async def get_technical_indicators_snapshot(
        symbol: str,
        timeframe: str = "H1",
        *,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> Dict[str, Any]:
        sym = symbol.strip().upper().replace("/", "")
        tf = timeframe.upper()
        store = resolve_port("service_market_store", ServiceMarketStorePort)
        indicators_map, has_rows = await store.get_technical_indicators_snapshot_rows(
            sym,
            tf,
            limit=20,
            tx_opener=session_factory,
        )

        if not has_rows:
            try:
                from monika.application.services.technical_indicator_service import (
                    TechnicalIndicatorService as TechnicalIndicatorCalculator,
                )
                from monika.core.config.settings import load_settings

                settings = load_settings() or {}
                if session_factory is not None:
                    async with session_factory() as session:
                        calc = TechnicalIndicatorCalculator(session, settings)
                        snapshot = await calc.get_snapshot(sym, tf)
                else:
                    calc = TechnicalIndicatorCalculator(None, settings)
                    snapshot = await calc.get_snapshot(sym, tf)
                if snapshot:
                    indicators_map = dict(snapshot)
            except Exception as e:
                logger.debug("Indicator calculation on the fly failed for %s: %s", sym, e)

        return {
            "symbol": sym,
            "timeframe": tf,
            "indicators": indicators_map,
            "total_indicators": len(indicators_map),
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }

    @staticmethod
    async def get_market_structure_levels(
        symbol: str,
        timeframe: str = "H4",
        *,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> Dict[str, Any]:
        sym = symbol.strip().upper().replace("/", "")
        tf = timeframe.upper()
        store = resolve_port("service_market_store", ServiceMarketStorePort)
        smc = await store.get_market_structure_snapshot(
            sym,
            tf,
            include_liquidity=False,
            tx_opener=session_factory,
        )
        raw_sbs = smc.get("structure_breaks")
        sb_list = raw_sbs if isinstance(raw_sbs, list) else []
        return {
            "symbol": sym,
            "timeframe": tf,
            "order_blocks": smc.get("order_blocks") or [],
            "structure_breaks": [
                {
                    "id": sb.get("id"),
                    "type": sb.get("type"),
                    "direction": sb.get("direction"),
                    "price": sb.get("price"),
                    "formed_at": sb.get("formed_at"),
                }
                for sb in sb_list
                if isinstance(sb, dict)
            ],
            "fair_value_gaps": smc.get("fair_value_gaps") or [],
            "timesfm_cone": smc.get("timesfm_cone"),
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }

    @staticmethod
    async def get_market_candles(
        symbol: str,
        timeframe: str = "H4",
        count: int = 150,
        *,
        mt5_client: Any = None,
    ) -> Dict[str, Any]:
        sym = symbol.strip().upper().replace("/", "")
        tf = timeframe.upper()
        candles: List[Dict[str, Any]] = []
        if mt5_client and hasattr(mt5_client, "get_ohlcv"):
            try:
                df = await mt5_client.get_ohlcv(sym, timeframe=tf, count=count)
                if df is not None and not df.empty:
                    candles = _extract_candles_from_df(df)
            except Exception as e:
                logger.debug("Live candle fetch for %s failed: %s", sym, e)

        if not candles:
            logger.warning("[MarketData] Broker & DB candles unavailable for %s (%s); failing closed.", sym, tf)
            return {
                "symbol": sym,
                "timeframe": tf,
                "count": 0,
                "status": "unavailable",
                "is_synthetic": False,
                "candles": [],
            }

        return {
            "symbol": sym,
            "timeframe": tf,
            "count": len(candles),
            "status": "ok",
            "is_synthetic": False,
            "candles": candles,
        }

    @staticmethod
    async def get_chart_config_bundle(
        *,
        session: Any = None,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> Dict[str, Any]:
        store = resolve_port("service_market_store", ServiceMarketStorePort)
        raw_bundle = await store.get_chart_workspace_bundle(tx=session, tx_opener=session_factory)
        raw_global_obj = raw_bundle.get("global")
        raw_global: dict[str, Any] = dict(raw_global_obj) if isinstance(raw_global_obj, dict) else {}
        global_cfg = {
            **normalize_chart_workspace_config(raw_global),
            **({"scope": raw_global["scope"]} if "scope" in raw_global else {"scope": "global"}),
            **({"symbol": raw_global["symbol"]} if "symbol" in raw_global else {"symbol": ""}),
        }
        symbol_map: dict[str, dict[str, Any]] = {}
        raw_symbols = raw_bundle.get("symbols")
        if isinstance(raw_symbols, dict):
            for sym_key, sym_raw in raw_symbols.items():
                symbol_map[str(sym_key)] = {
                    **normalize_chart_workspace_config(sym_raw if isinstance(sym_raw, dict) else {}),
                    "scope": sym_raw.get("scope", "symbol") if isinstance(sym_raw, dict) else "symbol",
                    "symbol": sym_raw.get("symbol", sym_key) if isinstance(sym_raw, dict) else sym_key,
                }
        return {
            "global": global_cfg,
            "symbols": symbol_map,
            "presets": CHART_WORKSPACE_PRESETS,
            "updated_at": datetime.now(UTC).isoformat(),
        }

    @staticmethod
    async def save_chart_config(
        *,
        scope: str,
        symbol: Optional[str],
        config: Dict[str, Any],
        session: Any = None,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> Dict[str, Any]:
        norm_cfg = normalize_chart_workspace_config(config)
        key = symbol.strip().upper() if scope == "symbol" and symbol else "global"
        store = resolve_port("service_market_store", ServiceMarketStorePort)
        await store.save_chart_workspace_preference(key, norm_cfg, tx=session, tx_opener=session_factory)
        return {
            "status": "ok",
            "scope": scope,
            "symbol": key if key != "global" else None,
            "config": norm_cfg,
        }

    @staticmethod
    async def delete_chart_config(
        symbol: str,
        *,
        session: Any = None,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> Dict[str, Any]:
        sym_clean = symbol.strip().upper().replace("/", "")
        store = resolve_port("service_market_store", ServiceMarketStorePort)
        await store.delete_chart_workspace_preference(sym_clean, tx=session, tx_opener=session_factory)
        return {"status": "ok", "symbol": sym_clean}

    @classmethod
    async def get_chart_workspace(
        cls,
        *,
        symbol: str,
        timeframe: Optional[str] = None,
        count: int = 250,
        mt5_client: Any = None,
        session: Any = None,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> Dict[str, Any]:
        sym = symbol.strip().upper().replace("/", "")
        store = resolve_port("service_market_store", ServiceMarketStorePort)
        raw_ws_cfg = await store.resolve_chart_workspace_config(sym, tx=session, tx_opener=session_factory)
        workspace_config = {
            **normalize_chart_workspace_config(raw_ws_cfg),
            **({"scope": raw_ws_cfg["scope"]} if "scope" in raw_ws_cfg else {}),
            **({"symbol": raw_ws_cfg["symbol"]} if "symbol" in raw_ws_cfg else {}),
        }

        tf = (timeframe or str(workspace_config.get("timeframe") or "H4")).strip().upper()
        if tf not in _TF_DURATION_MAP:
            raise ValueError(f"Invalid timeframe '{tf}'. Supported timeframes: {', '.join(_TF_DURATION_MAP.keys())}")

        workspace_config = {**workspace_config, "timeframe": tf}
        fetch_count = min(1000, count + 220)
        candles: list[dict[str, Any]] = []
        source = "live_broker"

        if mt5_client and hasattr(mt5_client, "get_ohlcv"):
            try:
                df_broker = await mt5_client.get_ohlcv(sym, timeframe=tf, count=fetch_count)
                if df_broker is not None and not df_broker.empty:
                    candles = _extract_candles_from_df(df_broker)
            except Exception as e:
                logger.debug("Broker candle fetch for %s failed: %s", sym, e)

        db_bundle = await store.load_chart_workspace_db_bundle(
            sym,
            timeframe=tf,
            fetch_count=fetch_count,
            need_candles=not bool(candles),
            tx=session,
            tx_opener=session_factory,
        )

        if not candles:
            db_candles = db_bundle.get("candles")
            if isinstance(db_candles, list) and db_candles:
                source = "database"
                candles = [dict(c) for c in db_candles if isinstance(c, dict)]

        if not candles:
            source = "unavailable"
            visible_candles: list[dict[str, Any]] = []
            eval_res: dict[str, Any] = {
                "workspace_config": workspace_config,
                "series": {},
                "pivot_points": {},
                "summary": {},
                "overall": "UNAVAILABLE",
            }
        else:
            visible_candles = candles[-count:]
            full_df = pd.DataFrame(
                [
                    {
                        "timestamp": c["time"],
                        "open": c["open"],
                        "high": c["high"],
                        "low": c["low"],
                        "close": c["close"],
                        "volume": c["volume"],
                    }
                    for c in candles
                ]
            )
            eval_res = await asyncio.to_thread(evaluate_workspace_indicators, full_df, workspace_config, count)
            if workspace_config.get("custom_indicators"):
                from monika.application.services.custom_indicator_service import CustomIndicatorService

                custom_series, custom_summary = await CustomIndicatorService.evaluate_workspace_custom_indicators(
                    full_df,
                    workspace_config,
                    max_bars=count,
                    session_getter=session_factory,
                )
                if custom_series:
                    eval_res["series"].update(custom_series)
                if custom_summary:
                    eval_res["summary"].update(custom_summary)

        raw_smc = db_bundle.get("smc")
        smc: dict[str, Any] = dict(raw_smc) if isinstance(raw_smc, dict) else {}
        raw_ob = smc.get("order_blocks")
        ob_rows: list[Any] = list(raw_ob) if isinstance(raw_ob, list) else []
        raw_sb = smc.get("structure_breaks")
        sb_rows: list[Any] = list(raw_sb) if isinstance(raw_sb, list) else []
        raw_fvg = smc.get("fair_value_gaps")
        fvg_rows: list[Any] = list(raw_fvg) if isinstance(raw_fvg, list) else []
        raw_liq = smc.get("liquidity_zones")
        liq_rows: list[Any] = list(raw_liq) if isinstance(raw_liq, list) else []
        timesfm_cone = smc.get("timesfm_cone")

        structure_payload = {
            "order_blocks": [
                {
                    "id": ob.get("id"),
                    "direction": ob.get("direction"),
                    "type": ob.get("direction"),
                    "price_high": ob.get("price_high"),
                    "price_low": ob.get("price_low"),
                    "top": ob.get("price_high"),
                    "bottom": ob.get("price_low"),
                    "formed_at": ob.get("formed_at"),
                }
                for ob in ob_rows
                if isinstance(ob, dict)
            ],
            "structure_breaks": sb_rows,
            "breaks": sb_rows,
            "fair_value_gaps": [
                {
                    "id": f.get("id"),
                    "direction": f.get("direction"),
                    "type": f.get("direction"),
                    "gap_high": f.get("gap_high"),
                    "gap_low": f.get("gap_low"),
                    "top": f.get("gap_high"),
                    "bottom": f.get("gap_low"),
                    "formed_at": f.get("formed_at"),
                }
                for f in fvg_rows
                if isinstance(f, dict)
            ],
            "liquidity_zones": liq_rows,
            "liquidity_pools": liq_rows,
            "timesfm_cone": timesfm_cone,
            "timesfm": timesfm_cone,
        }

        raw_positions = db_bundle.get("active_positions")
        active_positions: list[dict[str, Any]] = (
            [dict(p) for p in raw_positions if isinstance(p, dict)] if isinstance(raw_positions, list) else []
        )
        raw_proposal = db_bundle.get("latest_ai_proposal")
        latest_ai_proposal: Optional[dict[str, Any]] = dict(raw_proposal) if isinstance(raw_proposal, dict) else None

        return {
            "symbol": sym,
            "timeframe": tf,
            "count": len(visible_candles),
            "source": source,
            "workspace_config": eval_res["workspace_config"],
            "config": eval_res["workspace_config"],
            "candles": visible_candles,
            "indicator_series": eval_res["series"],
            "indicators": eval_res["series"],
            "pivot_points": eval_res["pivot_points"],
            "indicator_summary": {
                **eval_res["summary"],
                "_overall": eval_res["overall"],
            },
            "structure": structure_payload,
            "active_positions": active_positions,
            "positions": active_positions,
            "latest_ai_proposal": latest_ai_proposal,
            "ai_proposals": [latest_ai_proposal] if latest_ai_proposal else [],
        }
