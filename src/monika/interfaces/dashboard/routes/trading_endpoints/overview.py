# ==============================================================================
# File: interfaces/dashboard/routes/trading_endpoints/overview.py
# Description: Overview, activity, performance metrics, and SSVP health endpoints
# ==============================================================================

from __future__ import annotations

import logging
from typing import List, Optional

from fastapi import APIRouter, Query

from monika.application.services.dashboard_query_service import DashboardQueryService
from monika.interfaces.dashboard.routes.common import get_dashboard_dependency
from monika.interfaces.dashboard.schemas import (
    ActivityLogItem,
    AnalysisQualityRealtimeResponse,
    EdgeMetricsResponse,
    FactorAnalysisResponse,
    OverviewResponse,
    PaperTradingStatsResponse,
    SSVPHealthResponse,
)

logger = logging.getLogger("TradingAgent.DashboardAPI.Trading.Overview")

overview_router = APIRouter()


@overview_router.get("/api/v1/overview", response_model=OverviewResponse, tags=["Dashboard"])
async def get_overview():
    """Data metrik ringkas untuk highlight kartu dashboard."""
    return await DashboardQueryService.get_overview(
        mt5_client=get_dashboard_dependency("mt5_client"),
        settings=get_dashboard_dependency("settings"),
    )


@overview_router.get("/api/v1/paper-trading", response_model=PaperTradingStatsResponse, tags=["Performance"])
async def get_paper_trading_stats():
    """Rangkuman PnL paper trading, win rate & detail performa."""
    return await DashboardQueryService.get_paper_trading_stats()


@overview_router.get("/api/v1/activity", response_model=List[ActivityLogItem], tags=["Activity"])
async def get_activity(
    limit: int = Query(default=50, ge=1, le=200),
    category: Optional[str] = Query(default=None, description="Filter by category"),
    offset: int = Query(default=0, ge=0),
):
    """Log aktivitas (berdukungan paginasi & filter)."""
    return await DashboardQueryService.get_activity(limit=limit, category=category, offset=offset)


@overview_router.get("/api/v1/factor-analysis", response_model=FactorAnalysisResponse, tags=["Performance"])
async def get_factor_analysis():
    """Mengukur seberapa akurat confluence factor vs PnL sesungguhnya."""
    return await DashboardQueryService.get_factor_analysis()


@overview_router.get("/api/v1/edge-metrics", response_model=EdgeMetricsResponse, tags=["Performance"])
async def get_edge_metrics():
    """Key metrics untuk monitoring apakah sistem masih memiliki edge positif."""
    return await DashboardQueryService.get_edge_metrics()


@overview_router.get(
    "/api/v1/analysis-quality-realtime",
    response_model=AnalysisQualityRealtimeResponse,
    tags=["Performance"],
)
async def get_analysis_quality_realtime():
    """Real-time analysis quality metrics for monitoring dashboard."""
    return await DashboardQueryService.get_analysis_quality_realtime()


@overview_router.get("/api/v1/ssvp-health", response_model=SSVPHealthResponse, tags=["SSVP"])
async def get_ssvp_health():
    """Monitor metric performa SSVP."""
    return await DashboardQueryService.get_ssvp_health()
