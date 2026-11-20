# ==============================================================================
# File: analysis/tools/handlers/verified_snapshot.py
# ==============================================================================

import json
import logging
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

import monika.core.primitives.clock as clock
from monika.application.analysis.tools.base_handler import ToolHandler
from monika.application.analysis.tools.registry import register_tool
from monika.infrastructure.database.models import PriceOHLCV, SRZone

logger = logging.getLogger("TradingAgent.VerifiedSnapshotHandler")


@register_tool(
    "get_verified_market_snapshot",
    aliases=["verified_snapshot", "market_snapshot_ground_truth"],
    category="TECHNICAL",
    parallel_safe=True,
)
class VerifiedMarketSnapshotHandler(ToolHandler):
    """Deterministic ground-truth market snapshot.

    Serves as an anti-hallucination anchor (H-7). Analysis agents treat
    these computed levels and indicators as immutable ground truth.
    """

    name = "get_verified_market_snapshot"
    category = "TECHNICAL"
    parallel_safe = True

    async def execute(
        self, args: Dict[str, Any], session: AsyncSession, executor: Optional[Any] = None, **kwargs
    ) -> Any:
        symbol = args.get("symbol", "")
        if not symbol and executor and hasattr(executor, "symbol"):
            symbol = executor.symbol or ""
        symbol = symbol.strip().upper().replace("/", "")

        if not symbol:
            return {"error": "Symbol is required for verified market snapshot"}

        # 1. Fetch latest OHLCV bar
        stmt = (
            select(PriceOHLCV)
            .where(PriceOHLCV.symbol == symbol, PriceOHLCV.timeframe == "H1")
            .order_by(desc(PriceOHLCV.timestamp))
            .limit(1)
        )
        res = await session.execute(stmt)
        bar = res.scalar_one_or_none()

        last_bar = None
        is_stale = False
        staleness_warning = None
        if bar:
            last_bar = {
                "timestamp": bar.timestamp.isoformat() if bar.timestamp else None,
                "open": float(bar.open),
                "high": float(bar.high),
                "low": float(bar.low),
                "close": float(bar.close),
                "volume": float(bar.volume or 0),
                "timeframe": "H1",
            }
            try:
                from monika.infrastructure.data_ingestion.sources.validators import (
                    StaleDataError,
                    validate_ohlcv_freshness,
                )

                validate_ohlcv_freshness(
                    [
                        {
                            "timestamp": bar.timestamp,
                            "open": bar.open,
                            "high": bar.high,
                            "low": bar.low,
                            "close": bar.close,
                        }
                    ],
                    symbol=symbol,
                    reference_date=clock.now(),
                    max_stale_days=5,
                )
            except Exception as stale_err:
                is_stale = True
                staleness_warning = str(stale_err)
                logger.warning(f"[VerifiedSnapshot] Staleness check flagged for {symbol}: {stale_err}")
        else:
            # Fallback to MT5 current tick if available
            try:
                from monika.infrastructure.brokers.mt5_client import get_mt5_client

                client = get_mt5_client()
                if client and (getattr(client, "_connected", False) or getattr(client, "connected", False)):
                    tick = await client.get_current_price(symbol)
                    if tick:
                        last_bar = {
                            "timestamp": clock.now().isoformat(),
                            "bid": tick.get("bid"),
                            "ask": tick.get("ask"),
                            "mid": (tick.get("bid", 0) + tick.get("ask", 0)) / 2
                            if tick.get("bid") and tick.get("ask")
                            else None,
                            "timeframe": "TICK",
                        }
            except Exception as e:
                logger.debug(f"MT5 tick fetch fallback skipped: {e}")

        # 2. Compute key technical indicators deterministically
        indicators = {}
        try:
            from monika.application.services.technical_indicator_service import (
                TechnicalIndicatorService as TechnicalIndicatorCalculator,
            )

            calc_settings = self.settings or getattr(executor, "settings", {}) or {}
            calc = TechnicalIndicatorCalculator(session, calc_settings)
            snap = await calc.get_snapshot(symbol=symbol, timeframe="H1")
            if snap:
                indicators = snap
        except Exception as e:
            logger.debug(f"Technical indicator calculation for snapshot: {e}")

        # 3. Retrieve Key S/R Zones
        sr_zones = []
        try:
            stmt_sr = select(SRZone).where(SRZone.symbol == symbol).order_by(desc(SRZone.last_touched)).limit(5)
            res_sr = await session.execute(stmt_sr)
            for z in res_sr.scalars().all():
                sr_zones.append(
                    {
                        "type": getattr(z, "zone_type", "support_resistance"),
                        "price_high": float(z.price_high),
                        "price_low": float(z.price_low),
                        "strength": z.strength,
                        "timeframe": z.timeframe,
                    }
                )
        except Exception as e:
            logger.debug(f"SR Zone fetch for snapshot: {e}")

        strict_fail_closed = bool(
            args.get("fail_closed")
            or (self.settings or {}).get("snapshot_strict_fail_closed")
            or (getattr(executor, "settings", {}) or {}).get("snapshot_strict_fail_closed")
        )

        if last_bar is None:
            is_stale = True
            staleness_warning = f"No recent OHLCV or tick market data available for '{symbol}'."
            if strict_fail_closed:
                return {
                    "symbol": symbol,
                    "status": "DATA_UNAVAILABLE_REJECTED",
                    "error": staleness_warning,
                    "is_stale": True,
                    "computed_at": clock.now().isoformat(),
                }

        if is_stale and strict_fail_closed:
            return {
                "symbol": symbol,
                "status": "STALE_DATA_REJECTED",
                "error": f"Market data for '{symbol}' is stale ({staleness_warning}). Fail-closed anchor.",
                "is_stale": True,
                "staleness_warning": staleness_warning,
                "last_bar": last_bar,
                "indicators": indicators,
                "support_resistance": sr_zones,
                "computed_at": clock.now().isoformat(),
            }

        payload = {
            "symbol": symbol,
            "status": "VERIFIED_GROUND_TRUTH",
            "warning": "THIS IS DETERMINISTIC GROUND TRUTH. Quote these numbers exactly in your thesis. Do NOT estimate or hallucinate price levels.",
            "is_stale": is_stale,
            "staleness_warning": staleness_warning,
            "last_bar": last_bar,
            "indicators": indicators,
            "support_resistance": sr_zones,
            "computed_at": clock.now().isoformat(),
        }
        return payload
