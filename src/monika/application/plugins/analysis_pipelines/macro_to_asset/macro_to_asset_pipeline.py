# ==============================================================================
# File: plugins/analysis_pipelines/macro_to_asset/macro_to_asset_pipeline.py
# ==============================================================================

"""
Macro-to-Asset Two-Stage Analysis Pipeline Plugin.
The canonical institutional analysis style in Monika.
Executes Macro Fundamentals (Stage 1) -> Per-Asset Reasoning & Debate (Stage 2) -> Proposals.
"""

from __future__ import annotations

import inspect
import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from sqlalchemy.ext.asyncio import AsyncSession

from monika.application.analysis.pipeline_plugin import AnalysisPipelinePlugin
from monika.application.plugins.engine.contract import PluginCategory, PluginMetadata, PluginOrigin
from monika.domain.risk.trade_proposal import TradeProposal

logger = logging.getLogger("TradingAgent.Plugins.MacroToAssetPipeline")


class MacroToAssetPipeline(AnalysisPipelinePlugin):
    """Canonical two-stage macro-to-asset pipeline delegating to GraphCycleScheduler or LangGraph."""

    metadata = PluginMetadata(
        id="macro_to_asset",
        name="Macro-to-Asset Two-Stage Analysis Pipeline",
        version="1.0.0",
        category=PluginCategory.ANALYSIS_PIPELINE,
        description="Institutional 2-stage macro-to-asset pipeline with multi-agent debate and reflection",
        author="Monika Core Team",
        origin=PluginOrigin.BUILTIN,
        is_core=True,
    )

    def __init__(self, scheduler: Optional[Any] = None, settings: Optional[dict] = None, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.scheduler = scheduler
        self.settings = settings or getattr(self, "config", {}) or {}
        self.graph: Any = None
        self._container: Any = None
        self._last_cycle_time: Optional[datetime] = None
        self._cycles_completed: int = 0
        self._proposals_generated: int = 0
        self._last_cycle_telemetry: Dict[str, Any] = {}

    async def on_register(self, container: Any, event_bus: Any) -> None:
        self._container = container
        if self.scheduler is None and container is not None:
            self.scheduler = container.get("cycle_scheduler")
        logger.info("[MacroToAssetPipeline] Registered in DI container")

    async def on_preflight(self, container: Any) -> tuple[bool, List[str]]:
        try:
            from monika.application.graph.workflow import build_trading_graph

            _ = build_trading_graph
        except ImportError as e:
            return False, [f"LangGraph workflow dependency missing: {e}"]
        return True, []

    @staticmethod
    def _extract_proposals(raw_res: Any) -> List[TradeProposal]:
        proposals: List[TradeProposal] = []
        if isinstance(raw_res, list):
            for item in raw_res:
                if isinstance(item, TradeProposal):
                    proposals.append(item)
            return proposals
        if not isinstance(raw_res, dict):
            return proposals
        for item in raw_res.get("proposals", []) or []:
            if isinstance(item, TradeProposal):
                proposals.append(item)
        for item in raw_res.get("actionable_trades", []) or []:
            sym = None
            payload = None
            if isinstance(item, (tuple, list)) and len(item) >= 2:
                sym, payload = item[0], item[1]
            elif isinstance(item, dict):
                sym = item.get("symbol")
                payload = item
            if isinstance(payload, dict) and sym:
                direction = str(payload.get("decision") or payload.get("direction") or "").upper()
                if direction in ("BUY", "SELL"):
                    entry = float(payload.get("current_price") or payload.get("entry_price") or 0.0)
                    sl = float(payload.get("stop_loss") or 0.0)
                    tp = float(payload.get("take_profit") or 0.0)
                    if entry > 0 and sl > 0:
                        proposals.append(
                            TradeProposal(
                                symbol=str(sym),
                                direction=direction,
                                entry_price=entry,
                                stop_loss=sl,
                                take_profit=tp,
                                lot_size=float(payload.get("lot_size") or 0.0),
                                confluence_score=float(payload.get("confidence") or 0.0),
                                allow_open_tp=(tp <= 0.0),
                                metadata={
                                    "analysis_id": payload.get("analysis_id"),
                                    "source_strategy_id": payload.get("source_strategy_id") or "macro_to_asset",
                                },
                            )
                        )
        return proposals

    async def execute_analysis_cycle(
        self, session: AsyncSession, asset_universe: List[str], forced: bool = False, **kwargs
    ) -> List[TradeProposal]:
        """Execute the 2-stage macro-to-asset workflow and return TradeProposal instances."""
        logger.info(
            "[MacroToAssetPipeline] Executing 2-stage macro-to-asset cycle for %s (forced=%s)",
            asset_universe,
            forced,
        )
        self._last_cycle_time = datetime.now(timezone.utc)
        self._cycles_completed += 1
        proposals: List[TradeProposal] = []

        scheduler = self.scheduler or (self._container.get("cycle_scheduler") if self._container else None)
        if scheduler is not None:
            if hasattr(scheduler, "run_cycle"):
                res = await scheduler.run_cycle(session, forced=forced)
            elif hasattr(scheduler, "run_once"):
                sig = inspect.signature(scheduler.run_once)
                if "session" in sig.parameters:
                    res = await scheduler.run_once(session=session, forced=forced)
                else:
                    res = (
                        await scheduler.run_once(forced=forced)
                        if "forced" in sig.parameters
                        else await scheduler.run_once()
                    )
            else:
                res = None
            proposals.extend(self._extract_proposals(res))
        elif asset_universe:
            from monika.application.graph.workflow import build_trading_graph
            from monika.application.scheduler.adhoc_proxy import AdHocCycleContext

            if self.graph is None:
                self.graph = build_trading_graph()
            ctx = AdHocCycleContext(
                settings=self.settings,
                symbols=list(asset_universe),
                container=self._container,
            )
            state = {
                "symbols": list(asset_universe),
                "forced": forced,
                "actionable_trades": [],
                "summary": {},
                "errors": [],
                "should_pause": False,
            }
            from uuid import uuid4

            final_state = await self.graph.ainvoke(
                state,
                config={
                    "configurable": {
                        "scheduler": ctx,
                        "thread_id": f"macro_to_asset_{uuid4().hex[:8]}",
                    }
                },
            )
            proposals.extend(self._extract_proposals(final_state))

        self._proposals_generated += len(proposals)
        self._last_cycle_telemetry = {
            "pipeline": "macro_to_asset",
            "pipeline_id": self.metadata.id,
            "pipeline_name": self.metadata.name,
            "assets_evaluated": len(asset_universe),
            "cycles_completed": self._cycles_completed,
            "proposals_generated": self._proposals_generated,
            "last_cycle_time": self._last_cycle_time.isoformat(),
            "scheduler_attached": scheduler is not None,
            "status": "COMPLETED",
        }
        return proposals

    def get_pipeline_telemetry(self) -> Dict[str, Any]:
        if self._last_cycle_telemetry:
            return dict(self._last_cycle_telemetry)
        return {
            "pipeline_id": self.metadata.id,
            "pipeline_name": self.metadata.name,
            "cycles_completed": self._cycles_completed,
            "proposals_generated": self._proposals_generated,
            "last_cycle_time": self._last_cycle_time.isoformat() if self._last_cycle_time else None,
            "scheduler_attached": self.scheduler is not None,
        }
