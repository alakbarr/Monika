# ==============================================================================
# File: plugins/analysis_pipelines/technical_scalping/scalping_pipeline.py
# ==============================================================================

"""
Technical & Price Action Scalping Pipeline Plugin.
Evaluates M5/M15 market structure (order blocks / liquidity sweeps / FVG) and
technical momentum indicators to produce TradeProposal candidates routed through RiskGate.
"""

from __future__ import annotations

import logging
import math
from typing import Any, Dict, List

from monika.application.analysis.pipeline_plugin import AnalysisPipelinePlugin
from monika.application.plugins.engine.contract import PluginCategory, PluginMetadata, PluginOrigin
from monika.domain.risk.trade_proposal import TradeProposal

logger = logging.getLogger("TradingAgent.Plugins.TechnicalScalpingPipeline")


class TechnicalScalpingPipeline(AnalysisPipelinePlugin):
    """Agile M5/M15 SMC + momentum technical scalping pipeline."""

    metadata = PluginMetadata(
        id="technical_scalping",
        name="Technical & Price Action Scalping Pipeline",
        version="1.0.0",
        category=PluginCategory.ANALYSIS_PIPELINE,
        description="Agile technical SMC and liquidity sweep scalping pipeline bypassing macro stage",
        author="Monika Core Team",
        origin=PluginOrigin.BUILTIN,
        is_core=False,
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.timeframes = self.config.get("timeframes", ["M5", "M15"])
        self._telemetry: Dict[str, Any] = {}

    async def on_register(self, container: Any, event_bus: Any) -> None:
        logger.info("[TechnicalScalpingPipeline] Registered with timeframes: %s", self.timeframes)

    async def on_preflight(self, container: Any) -> tuple[bool, List[str]]:
        return True, []

    async def execute_analysis_cycle(
        self, session: Any, asset_universe: List[str], forced: bool = False, **kwargs
    ) -> List[TradeProposal]:
        """Evaluate M5/M15 market structure and indicators to emit valid TradeProposal objects."""
        del forced
        from monika.application.services.market_structure_service import MarketStructureService
        from monika.application.services.technical_indicator_service import TechnicalIndicatorService

        settings = kwargs.get("settings") or self.config or {}
        struct_svc = MarketStructureService(session=session, settings=settings)
        ind_svc = TechnicalIndicatorService(session=session, settings=settings)
        tf = self.timeframes[0] if self.timeframes else "M15"
        proposals: List[TradeProposal] = []

        for symbol in asset_universe:
            try:
                struct_snap = await struct_svc.get_structure_snapshot(symbol, tf)
                ind_snap = await ind_svc.get_snapshot(symbol, tf)
                if not isinstance(struct_snap, dict) or not isinstance(ind_snap, dict):
                    continue

                price = float(ind_snap.get("close") or ind_snap.get("price") or 0.0)
                atr = float(ind_snap.get("atr_14") or ind_snap.get("ATR_14") or 0.0)
                rsi = float(ind_snap.get("rsi_14") or ind_snap.get("RSI_14") or 50.0)
                if not math.isfinite(price) or price <= 0.0 or not math.isfinite(atr) or atr <= 0.0:
                    continue

                trend = str(struct_snap.get("trend") or struct_snap.get("bias") or "").lower()
                order_blocks = struct_snap.get("order_blocks") or []
                sweeps = struct_snap.get("liquidity_sweeps") or []

                direction = ""
                if trend in ("bullish", "up") and rsi <= 45.0 and (order_blocks or sweeps):
                    direction = "BUY"
                elif trend in ("bearish", "down") and rsi >= 55.0 and (order_blocks or sweeps):
                    direction = "SELL"

                if not direction:
                    continue

                sl = price - (1.5 * atr) if direction == "BUY" else price + (1.5 * atr)
                tp = price + (2.5 * atr) if direction == "BUY" else price - (2.5 * atr)
                if sl <= 0.0 or tp <= 0.0:
                    continue

                raw_conf = float(ind_snap.get("confluence_score") or 14.0)
                conf_score = min(20.0, max(0.0, raw_conf / 5.0 if raw_conf > 20.0 else raw_conf))
                proposals.append(
                    TradeProposal(
                        symbol=symbol,
                        direction=direction,
                        entry_price=price,
                        stop_loss=sl,
                        take_profit=tp,
                        lot_size=0.0,
                        confluence_score=conf_score,
                        metadata={
                            "source_strategy_id": "technical_scalping",
                            "timeframe": tf,
                            "rsi_14": rsi,
                            "atr_14": atr,
                        },
                    )
                )
            except Exception as sym_err:
                logger.warning("[TechnicalScalpingPipeline] Scan failed for %s: %s", symbol, sym_err)

        self._telemetry = {
            "pipeline": "technical_scalping",
            "timeframes": self.timeframes,
            "assets_evaluated": len(asset_universe),
            "proposals_generated": len(proposals),
            "status": "COMPLETED",
        }
        return proposals

    def get_pipeline_telemetry(self) -> Dict[str, Any]:
        return dict(self._telemetry)
