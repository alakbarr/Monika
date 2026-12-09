# ==============================================================================
# File: interfaces/dashboard/routes/trading_endpoints/analysis.py
# Description: Analytical assessments, decision dossiers, debate outcomes, and signals
# ==============================================================================

from __future__ import annotations

import logging
from typing import Dict, List, Optional

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse

from monika.application.services.brief_data_hub_service import BriefDataHubService
from monika.application.services.dashboard_analysis_service import DashboardAnalysisService
from monika.interfaces.dashboard.auth import require_owner_dep
from monika.interfaces.dashboard.schemas import (
    AnalysisItem,
    DebateOutcomesResponse,
    DecisionDistributionSymbolStats,
    DecisionDossierResponse,
    MT5SignalsResponse,
    TradeTriggersResponse,
    UnifiedSignalsResponse,
)

logger = logging.getLogger("TradingAgent.DashboardAPI.Trading.Analysis")

analysis_router = APIRouter(dependencies=[Depends(require_owner_dep)])


@analysis_router.get("/api/v1/analysis", response_model=List[AnalysisItem], tags=["Analysis"])
async def get_analysis(
    limit: int = Query(default=20, ge=1, le=100),
    symbol: Optional[str] = Query(default=None),
):
    """Riwayat analisis Stage 2 AI per aset."""
    return await DashboardAnalysisService.get_analysis(limit=limit, symbol=symbol)


@analysis_router.get(
    "/api/v1/analysis/decision-dossier/{analysis_id}",
    response_model=DecisionDossierResponse,
    tags=["Analysis"],
)
async def get_decision_dossier(
    analysis_id: str,
    ticket: Optional[int] = Query(None, description="Optional MT5 ticket filter for execution telemetry"),
):
    """1-Click Decision Dossier aggregating full decision lineage across Stages 1-5."""
    dossier = await DashboardAnalysisService.get_decision_dossier(analysis_id=analysis_id, ticket=ticket)
    if dossier is None:
        return JSONResponse(
            status_code=404,
            content={"detail": f"Decision Dossier not found for analysis/symbol '{analysis_id}'"},
        )
    return dossier


@analysis_router.get(
    "/api/v1/decision-distribution",
    response_model=Dict[str, DecisionDistributionSymbolStats],
    tags=["Analysis"],
)
async def get_decision_distribution():
    """Return 30-day decision distribution per symbol."""
    return await DashboardAnalysisService.get_decision_distribution()


@analysis_router.get("/api/v1/debate-outcomes", response_model=DebateOutcomesResponse, tags=["Analysis"])
async def get_debate_outcomes(limit: int = Query(default=20, ge=1, le=100)):
    """Ambil ringkasan hasil debate bull/bear & adjudikasi spesialis (M-4)."""
    return await DashboardAnalysisService.get_debate_outcomes(limit=limit)


@analysis_router.get("/api/v1/signals/mt5", response_model=MT5SignalsResponse, tags=["Execution"])
@analysis_router.get(
    "/api/v1/mt5/signals",
    response_model=MT5SignalsResponse,
    tags=["Execution"],
    include_in_schema=False,
)
async def get_mt5_signals(limit: int = Query(default=50, ge=1, le=200)):
    """Ambil riwayat sinyal dan korelasi eksekusi MT5 yang diperkaya dengan analisis AI (M-4)."""
    return await DashboardAnalysisService.get_mt5_signals(limit=limit)


@analysis_router.get("/api/v1/triggers", response_model=TradeTriggersResponse, tags=["Analysis"])
async def get_trade_triggers(status: Optional[str] = None, limit: int = Query(default=50, ge=1, le=200)):
    """Ambil daftar trade triggers kondisional (M-4)."""
    return await DashboardAnalysisService.get_trade_triggers(status=status, limit=limit)


@analysis_router.get("/api/v1/signals/unified", response_model=UnifiedSignalsResponse, tags=["Analysis"])
async def get_unified_signals(
    request: Request,
    symbol: Optional[str] = Query(default=None, description="Optional symbol filter, e.g. EURUSD"),
    limit: int = Query(default=50, ge=1, le=200),
):
    """Return separated AI discretionary/council signals, deterministic Quant signals, and concordant evaluations."""
    return await BriefDataHubService.get_unified_signals(limit=limit, symbol=symbol)
