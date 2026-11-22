# ==============================================================================
# File: application/services/market_workspace_service.py
# ==============================================================================

"""Application facade for Market Data, Technical Indicators, SMC, and Chart Workspace."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timezone
import json
import logging
from typing import Any, AsyncIterator, Callable, Dict, List, Optional

import numpy as np
import pandas as pd
from sqlalchemy import select

from monika.application.services.workspace_chart import (
    CHART_WORKSPACE_PRESETS,
    evaluate_workspace_indicators,
    normalize_chart_workspace_config,
)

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


def _default_session_factory() -> Any:
    from monika.infrastructure.database.db import AsyncSessionLocal

    return AsyncSessionLocal


@asynccontextmanager
async def _use_session(
    session: Any = None,
    session_factory: Optional[Callable[[], Any]] = None,
) -> AsyncIterator[Any]:
    if session is not None:
        yield session
        return
    factory = session_factory or _default_session_factory()
    async with factory() as owned_session:
        yield owned_session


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
        from monika.infrastructure.database.models import TechnicalIndicator

        sym = symbol.strip().upper().replace("/", "")
        tf = timeframe.upper()
        factory = session_factory or _default_session_factory()
        async with factory() as session:
            rows = (
                (
                    await session.execute(
                        select(TechnicalIndicator)
                        .where(TechnicalIndicator.symbol == sym)
                        .where(TechnicalIndicator.timeframe == tf)
                        .order_by(TechnicalIndicator.timestamp.desc())
                        .limit(20)
                    )
                )
                .scalars()
                .all()
            )
            indicators_map: Dict[str, Any] = {}
            for r in rows:
                if r.indicator_name not in indicators_map:
                    try:
                        val = json.loads(r.value_json) if isinstance(r.value_json, str) else r.value_json
                    except Exception:
                        val = r.value_json
                    indicators_map[r.indicator_name] = {
                        "value": val,
                        "timestamp": r.timestamp.isoformat() if r.timestamp else None,
                    }

            if not indicators_map:
                try:
                    from monika.application.services.technical_indicator_service import (
                        TechnicalIndicatorService as TechnicalIndicatorCalculator,
                    )
                    from monika.core.config.settings import load_settings

                    settings = load_settings() or {}
                    calc = TechnicalIndicatorCalculator(session, settings)
                    snapshot = await calc.get_snapshot(sym, tf)
                    if snapshot:
                        indicators_map = snapshot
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
        from monika.infrastructure.database.models import FVGZone, OrderBlock, StructureBreak

        sym = symbol.strip().upper().replace("/", "")
        tf = timeframe.upper()
        factory = session_factory or _default_session_factory()
        async with factory() as session:
            ob_rows = (
                (
                    await session.execute(
                        select(OrderBlock)
                        .where(OrderBlock.symbol == sym)
                        .where(OrderBlock.timeframe == tf)
                        .where(OrderBlock.mitigated_at.is_(None))
                        .order_by(OrderBlock.formed_at.desc())
                        .limit(10)
                    )
                )
                .scalars()
                .all()
            )
            sb_rows = (
                (
                    await session.execute(
                        select(StructureBreak)
                        .where(StructureBreak.symbol == sym)
                        .where(StructureBreak.timeframe == tf)
                        .order_by(StructureBreak.formed_at.desc())
                        .limit(10)
                    )
                )
                .scalars()
                .all()
            )
            fvg_rows = (
                (
                    await session.execute(
                        select(FVGZone)
                        .where(FVGZone.symbol == sym)
                        .where(FVGZone.timeframe == tf)
                        .where(FVGZone.filled_at.is_(None))
                        .order_by(FVGZone.formed_at.desc())
                        .limit(10)
                    )
                )
                .scalars()
                .all()
            )

            timesfm_cone = None
            try:
                from monika.infrastructure.ml.timesfm_engine import TimesFMEngine

                engine = TimesFMEngine()
                fc = await engine.get_latest_forecast(session, sym, timeframe=tf)
                if fc and isinstance(fc, dict) and not fc.get("is_fallback", False):
                    timesfm_cone = {
                        "generated_at": fc.get("generated_at"),
                        "quantiles": fc.get("quantiles", {}),
                        "reachability_envelope": fc.get("reachability_envelope", []),
                        "horizon_steps": fc.get("horizon_steps", 12),
                        "drift": fc.get("drift", 0.0),
                    }
            except Exception:
                logging.getLogger("monika.suppressed").debug("suppressed")

            return {
                "symbol": sym,
                "timeframe": tf,
                "order_blocks": [
                    {
                        "id": ob.id,
                        "direction": ob.direction,
                        "price_high": ob.price_high,
                        "price_low": ob.price_low,
                        "formed_at": ob.formed_at.isoformat() if ob.formed_at else None,
                    }
                    for ob in ob_rows
                ],
                "structure_breaks": [
                    {
                        "id": sb.id,
                        "type": sb.type,
                        "direction": sb.direction,
                        "price": sb.price,
                        "formed_at": sb.formed_at.isoformat() if sb.formed_at else None,
                    }
                    for sb in sb_rows
                ],
                "fair_value_gaps": [
                    {
                        "id": f.id,
                        "direction": f.direction,
                        "gap_high": f.gap_high,
                        "gap_low": f.gap_low,
                        "formed_at": f.formed_at.isoformat() if f.formed_at else None,
                    }
                    for f in fvg_rows
                ],
                "timesfm_cone": timesfm_cone,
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
                    t_arr = df["time"]
                    o_arr = df["open"].to_numpy(dtype=float)
                    h_arr = df["high"].to_numpy(dtype=float)
                    l_arr = df["low"].to_numpy(dtype=float)
                    c_arr = df["close"].to_numpy(dtype=float)
                    vol_col = (
                        "tick_volume" if "tick_volume" in df.columns else ("volume" if "volume" in df.columns else None)
                    )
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
        from monika.infrastructure.database.repositories.user_preference_repository import (
            SqlAlchemyUserPreferenceRepository,
        )

        async with _use_session(session=session, session_factory=session_factory) as db_session:
            repo = SqlAlchemyUserPreferenceRepository(db_session)
            raw_bundle = await repo.get_chart_workspace_bundle()
            raw_global = raw_bundle.get("global", {})
            global_cfg = {
                **normalize_chart_workspace_config(raw_global),
                **({"scope": raw_global["scope"]} if "scope" in raw_global else {"scope": "global"}),
                **({"symbol": raw_global["symbol"]} if "symbol" in raw_global else {"symbol": ""}),
            }
            symbol_map: dict[str, dict[str, Any]] = {}
            for sym_key, sym_raw in (raw_bundle.get("symbols") or {}).items():
                symbol_map[sym_key] = {
                    **normalize_chart_workspace_config(sym_raw),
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
        from monika.infrastructure.database.repositories.user_preference_repository import (
            CHART_WORKSPACE_CATEGORY,
            SqlAlchemyUserPreferenceRepository,
        )

        norm_cfg = normalize_chart_workspace_config(config)
        key = symbol.strip().upper() if scope == "symbol" and symbol else "global"
        async with _use_session(session=session, session_factory=session_factory) as db_session:
            repo = SqlAlchemyUserPreferenceRepository(db_session)
            await repo.set_preference(CHART_WORKSPACE_CATEGORY, key, norm_cfg)
            await db_session.commit()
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
        from monika.infrastructure.database.repositories.user_preference_repository import (
            CHART_WORKSPACE_CATEGORY,
            SqlAlchemyUserPreferenceRepository,
        )

        sym_clean = symbol.strip().upper().replace("/", "")
        async with _use_session(session=session, session_factory=session_factory) as db_session:
            repo = SqlAlchemyUserPreferenceRepository(db_session)
            await repo.delete_preference(CHART_WORKSPACE_CATEGORY, sym_clean)
            await db_session.commit()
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
        from monika.infrastructure.database.models import (
            AssetAnalysis,
            FVGZone,
            LiquidityZone,
            OrderBlock,
            PaperTradeRecord,
            Position,
            PriceOHLCV,
            RiskState,
            StructureBreak,
        )
        from monika.infrastructure.database.repositories import SystemConfigRepository
        from monika.infrastructure.database.repositories.user_preference_repository import (
            SqlAlchemyUserPreferenceRepository,
        )

        sym = symbol.strip().upper().replace("/", "")
        async with _use_session(session=session, session_factory=session_factory) as session:
            repo = SqlAlchemyUserPreferenceRepository(session)
            raw_ws_cfg = await repo.resolve_chart_workspace_config(sym)
            workspace_config = {
                **normalize_chart_workspace_config(raw_ws_cfg),
                **({"scope": raw_ws_cfg["scope"]} if "scope" in raw_ws_cfg else {}),
                **({"symbol": raw_ws_cfg["symbol"]} if "symbol" in raw_ws_cfg else {}),
            }

            tf = (timeframe or str(workspace_config.get("timeframe") or "H4")).strip().upper()
            if tf not in _TF_DURATION_MAP:
                raise ValueError(
                    f"Invalid timeframe '{tf}'. Supported timeframes: {', '.join(_TF_DURATION_MAP.keys())}"
                )

            workspace_config = {**workspace_config, "timeframe": tf}
            fetch_count = min(1000, count + 220)
            candles: list[dict[str, Any]] = []
            source = "live_broker"

            if mt5_client and hasattr(mt5_client, "get_ohlcv"):
                try:
                    df_broker = await mt5_client.get_ohlcv(sym, timeframe=tf, count=fetch_count)
                    if df_broker is not None and not df_broker.empty:
                        t_arr = df_broker["time"]
                        o_arr = df_broker["open"].to_numpy(dtype=float)
                        h_arr = df_broker["high"].to_numpy(dtype=float)
                        l_arr = df_broker["low"].to_numpy(dtype=float)
                        c_arr = df_broker["close"].to_numpy(dtype=float)
                        vol_col = (
                            "tick_volume"
                            if "tick_volume" in df_broker.columns
                            else ("volume" if "volume" in df_broker.columns else None)
                        )
                        v_arr = (
                            df_broker[vol_col].to_numpy(dtype=float)
                            if vol_col
                            else np.zeros(len(df_broker), dtype=float)
                        )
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
                except Exception as e:
                    logger.debug("Broker candle fetch for %s failed: %s", sym, e)

            if not candles:
                stmt_ohlcv = (
                    select(PriceOHLCV)
                    .where(PriceOHLCV.symbol == sym)
                    .where(PriceOHLCV.timeframe == tf)
                    .order_by(PriceOHLCV.timestamp.desc())
                    .limit(fetch_count)
                )
                res_ohlcv = await session.execute(stmt_ohlcv)
                db_rows = list(reversed(res_ohlcv.scalars().all()))
                if db_rows:
                    source = "database"
                    for r in db_rows:
                        ts = getattr(r, "canonical_timestamp", None) or getattr(r, "timestamp", None)
                        if ts is not None and hasattr(ts, "timestamp"):
                            t_val = int(ts.timestamp())
                        elif ts is not None:
                            try:
                                t_val = int(ts)
                            except ValueError, TypeError:
                                t_val = 0
                        else:
                            t_val = 0
                        candles.append(
                            {
                                "time": t_val,
                                "open": float(r.open),
                                "high": float(r.high),
                                "low": float(r.low),
                                "close": float(r.close),
                                "volume": float(r.volume or 0.0),
                            }
                        )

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

            ob_rows = (
                (
                    await session.execute(
                        select(OrderBlock)
                        .where(OrderBlock.symbol == sym)
                        .where(OrderBlock.timeframe == tf)
                        .where(OrderBlock.mitigated_at.is_(None))
                        .order_by(OrderBlock.formed_at.desc())
                        .limit(10)
                    )
                )
                .scalars()
                .all()
            )
            sb_rows = (
                (
                    await session.execute(
                        select(StructureBreak)
                        .where(StructureBreak.symbol == sym)
                        .where(StructureBreak.timeframe == tf)
                        .order_by(StructureBreak.formed_at.desc())
                        .limit(10)
                    )
                )
                .scalars()
                .all()
            )
            fvg_rows = (
                (
                    await session.execute(
                        select(FVGZone)
                        .where(FVGZone.symbol == sym)
                        .where(FVGZone.timeframe == tf)
                        .where(FVGZone.filled_at.is_(None))
                        .order_by(FVGZone.formed_at.desc())
                        .limit(10)
                    )
                )
                .scalars()
                .all()
            )
            liq_rows = (
                (
                    await session.execute(
                        select(LiquidityZone)
                        .where(LiquidityZone.symbol == sym)
                        .where(LiquidityZone.timeframe == tf)
                        .order_by(LiquidityZone.identified_at.desc())
                        .limit(10)
                    )
                )
                .scalars()
                .all()
            )

            timesfm_cone = None
            try:
                from monika.infrastructure.ml.timesfm_engine import TimesFMEngine

                engine = TimesFMEngine()
                fc = await engine.get_latest_forecast(session, sym, timeframe=tf)
                if fc and isinstance(fc, dict) and not fc.get("is_fallback", False):
                    timesfm_cone = {
                        "generated_at": fc.get("generated_at"),
                        "quantiles": fc.get("quantiles", {}),
                        "reachability_envelope": fc.get("reachability_envelope", []),
                        "horizon_steps": fc.get("horizon_steps", 12),
                        "drift": fc.get("drift", 0.0),
                    }
            except Exception:
                logging.getLogger("monika.suppressed").debug("suppressed")

            structure_breaks_list = [
                {
                    "id": sb.id,
                    "type": sb.type,
                    "direction": sb.direction,
                    "price": float(sb.price),
                    "time": int(sb.formed_at.timestamp())
                    if sb.formed_at and hasattr(sb.formed_at, "timestamp")
                    else None,
                    "formed_at": sb.formed_at.isoformat() if sb.formed_at else None,
                }
                for sb in sb_rows
            ]
            liquidity_zones_list = [
                {
                    "id": lq.id,
                    "type": lq.type,
                    "price": round((float(lq.zone_high) + float(lq.zone_low)) / 2.0, 5),
                    "zone_high": float(lq.zone_high),
                    "zone_low": float(lq.zone_low),
                    "identified_at": lq.identified_at.isoformat() if lq.identified_at else None,
                }
                for lq in liq_rows
            ]
            structure_payload = {
                "order_blocks": [
                    {
                        "id": ob.id,
                        "direction": ob.direction,
                        "type": ob.direction,
                        "price_high": float(ob.price_high),
                        "price_low": float(ob.price_low),
                        "top": float(ob.price_high),
                        "bottom": float(ob.price_low),
                        "formed_at": ob.formed_at.isoformat() if ob.formed_at else None,
                    }
                    for ob in ob_rows
                ],
                "structure_breaks": structure_breaks_list,
                "breaks": structure_breaks_list,
                "fair_value_gaps": [
                    {
                        "id": f.id,
                        "direction": f.direction,
                        "type": f.direction,
                        "gap_high": float(f.gap_high),
                        "gap_low": float(f.gap_low),
                        "top": float(f.gap_high),
                        "bottom": float(f.gap_low),
                        "formed_at": f.formed_at.isoformat() if f.formed_at else None,
                    }
                    for f in fvg_rows
                ],
                "liquidity_zones": liquidity_zones_list,
                "liquidity_pools": liquidity_zones_list,
                "timesfm_cone": timesfm_cone,
                "timesfm": timesfm_cone,
            }

            active_positions: list[dict[str, Any]] = []
            seen_tickets: set[int] = set()
            pos_rows = (
                (
                    await session.execute(
                        select(Position)
                        .where(Position.symbol == sym)
                        .where(Position.status.ilike("open"))
                        .order_by(Position.opened_at.desc())
                    )
                )
                .scalars()
                .all()
            )
            for p in pos_rows:
                ticket = p.mt5_ticket or p.id
                seen_tickets.add(ticket)
                sl_v = float(p.sl) if p.sl is not None else None
                tp_v = float(p.tp) if p.tp is not None else None
                pnl_v = float(p.pnl) if p.pnl is not None else 0.0
                active_positions.append(
                    {
                        "id": p.id,
                        "ticket": ticket,
                        "symbol": sym,
                        "direction": (p.direction or "BUY").lower(),
                        "volume": float(p.volume),
                        "entry_price": float(p.entry_price),
                        "sl": sl_v,
                        "tp": tp_v,
                        "stop_loss": sl_v,
                        "take_profit": tp_v,
                        "pnl": pnl_v,
                        "unrealized_pnl": pnl_v,
                    }
                )

            paper_rows = (
                (
                    await session.execute(
                        select(PaperTradeRecord)
                        .where(PaperTradeRecord.symbol == sym)
                        .where(PaperTradeRecord.status.ilike("open"))
                        .order_by(PaperTradeRecord.opened_at.desc())
                    )
                )
                .scalars()
                .all()
            )
            ref_equity: Optional[float] = None
            if paper_rows:
                risk_row = (
                    await session.execute(select(RiskState).order_by(RiskState.date.desc()).limit(1))
                ).scalar_one_or_none()
                cfg_repo = SystemConfigRepository(session)
                bal_cfg = await cfg_repo.get("account_balance") or await cfg_repo.get("initial_balance")
                if bal_cfg:
                    try:
                        b_val = float(bal_cfg)
                        if b_val > 0:
                            ref_equity = b_val
                    except ValueError, TypeError:
                        logging.getLogger("monika.suppressed").debug("suppressed")
                if ref_equity is None and risk_row and getattr(risk_row, "starting_balance", None):
                    sb_val = float(risk_row.starting_balance)
                    if sb_val > 0:
                        ref_equity = sb_val
                if ref_equity is not None and risk_row and risk_row.daily_pnl is not None:
                    ref_equity = max(1.0, ref_equity + float(risk_row.daily_pnl))
            for pt in paper_rows:
                ticket = pt.id
                if ticket in seen_tickets:
                    continue
                sl_v = float(pt.stop_loss) if pt.stop_loss is not None else None
                tp_v = float(pt.take_profit) if pt.take_profit is not None else None
                pnl_pct_v = float(pt.pnl_pct) if pt.pnl_pct is not None else None
                pnl_usd_v = (
                    round(ref_equity * (pnl_pct_v / 100.0), 2)
                    if (ref_equity is not None and pnl_pct_v is not None)
                    else None
                )
                active_positions.append(
                    {
                        "id": pt.id,
                        "ticket": ticket,
                        "symbol": sym,
                        "direction": (pt.direction or "BUY").lower(),
                        "volume": float(pt.requested_lot or 0.01),
                        "entry_price": float(pt.entry_price),
                        "sl": sl_v,
                        "tp": tp_v,
                        "stop_loss": sl_v,
                        "take_profit": tp_v,
                        "pnl": pnl_usd_v,
                        "unrealized_pnl": pnl_usd_v,
                        "pnl_pct": pnl_pct_v,
                    }
                )

            stmt_act = (
                select(AssetAnalysis)
                .where(AssetAnalysis.symbol == sym)
                .where(AssetAnalysis.decision.in_(["buy", "sell", "BUY", "SELL"]))
                .order_by(AssetAnalysis.generated_at.desc())
                .limit(1)
            )
            latest_row = (await session.execute(stmt_act)).scalar_one_or_none()
            if latest_row is None:
                stmt_any = (
                    select(AssetAnalysis)
                    .where(AssetAnalysis.symbol == sym)
                    .order_by(AssetAnalysis.generated_at.desc())
                    .limit(1)
                )
                latest_row = (await session.execute(stmt_any)).scalar_one_or_none()

            latest_ai_proposal: Optional[dict[str, Any]] = None
            if latest_row is not None:
                ts = getattr(latest_row, "timestamp", None) or getattr(latest_row, "generated_at", None)
                act = getattr(latest_row, "proposed_action", None) or getattr(latest_row, "decision", None) or "HOLD"
                entry_val: Optional[float] = None
                raw_entry_attr = getattr(latest_row, "entry_price", None)
                if isinstance(raw_entry_attr, (int, float)):
                    entry_val = float(raw_entry_attr)
                elif getattr(latest_row, "entry_zone", None):
                    try:
                        ez = json.loads(str(latest_row.entry_zone))
                        if isinstance(ez, dict) and isinstance(ez.get("price"), (int, float)):
                            entry_val = float(ez["price"])
                    except Exception:
                        logging.getLogger("monika.suppressed").debug("suppressed")
                raw_paa = getattr(latest_row, "price_at_analysis", None)
                if entry_val is None and isinstance(raw_paa, (int, float)):
                    entry_val = float(raw_paa)
                sl_v = float(latest_row.stop_loss) if latest_row.stop_loss is not None else None
                tp_v = float(latest_row.take_profit) if latest_row.take_profit is not None else None
                latest_ai_proposal = {
                    "analysis_id": latest_row.id,
                    "symbol": sym,
                    "decision": str(act).lower(),
                    "action": str(act).upper(),
                    "entry_price": entry_val,
                    "sl": sl_v,
                    "tp": tp_v,
                    "stop_loss": sl_v,
                    "take_profit": tp_v,
                    "confidence": float(latest_row.confidence) if latest_row.confidence is not None else None,
                    "confluence_score": int(latest_row.confluence_score)
                    if latest_row.confluence_score is not None
                    else None,
                    "generated_at": ts.isoformat() if ts is not None else None,
                    "created_at": ts.isoformat() if ts is not None else None,
                }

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
