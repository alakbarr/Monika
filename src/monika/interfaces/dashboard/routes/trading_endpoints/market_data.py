# ==============================================================================
# File: interfaces/dashboard/routes/trading_endpoints/market_data.py
# Description: Market candles, structural support/resistance levels, and indicator snapshots
# ==============================================================================

from __future__ import annotations

import logging
from typing import Any, AsyncGenerator, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from monika.application.services.market_workspace_service import MarketWorkspaceService
from monika.application.services.onboarding_service import OnboardingService
from monika.core.container import ServiceContainer
from monika.interfaces.dashboard.rbac import Role, require_role
from monika.interfaces.dashboard.routes.common import (
    _CONTAINER_DEP,
    get_dashboard_dependency,
    resolve_container_dependency,
    resolve_dashboard_container,
)
from monika.interfaces.dashboard.schemas import (
    ChartConfigBundleResponse,
    ChartConfigDeleteResponse,
    ChartConfigSaveRequest,
    ChartConfigSaveResponse,
    ChartWorkspaceResponse,
    MarketCandlesResponse,
    MarketStructureResponse,
    TechnicalIndicatorsResponse,
)

logger = logging.getLogger("TradingAgent.DashboardAPI.Trading.Market_data")

market_data_router = APIRouter()


async def get_db_session() -> AsyncGenerator[Any, None]:
    """Yield database session for FastAPI dependency injection."""
    async for s in OnboardingService.get_db():
        yield s


_DB_SESSION = Depends(get_db_session)


@market_data_router.get(
    "/api/v1/market/indicators/{symbol}",
    response_model=TechnicalIndicatorsResponse,
    tags=["Market Data"],
)
@require_role(Role.VIEWER)
async def get_technical_indicators_snapshot(
    symbol: str,
    timeframe: str = Query(default="H1", description="Timeframe e.g. M15, H1, H4, D1"),
):
    """Retrieve computed technical indicators (MA, RSI, MACD, BB, ATR) for a symbol."""
    return await MarketWorkspaceService.get_technical_indicators_snapshot(symbol=symbol, timeframe=timeframe)


@market_data_router.get(
    "/api/v1/market/structure/{symbol}",
    response_model=MarketStructureResponse,
    tags=["Market Data"],
)
@require_role(Role.VIEWER)
async def get_market_structure_levels(
    symbol: str,
    timeframe: str = Query(default="H4", description="Timeframe e.g. H1, H4, D1"),
):
    """Retrieve active Order Blocks, Structure Breaks, Fair Value Gaps, and TimesFM cone."""
    return await MarketWorkspaceService.get_market_structure_levels(symbol=symbol, timeframe=timeframe)


@market_data_router.get(
    "/api/v1/market/candles/{symbol}",
    response_model=MarketCandlesResponse,
    tags=["Market Data"],
)
@require_role(Role.VIEWER)
async def get_market_candles(
    symbol: str,
    timeframe: str = Query(default="H4", description="Timeframe e.g. M15, H1, H4, D1"),
    count: int = Query(default=150, ge=10, le=1000),
    container: ServiceContainer = _CONTAINER_DEP,
):
    """Retrieve OHLCV candlestick bars for financial Canvas charts."""
    eff_container = container if isinstance(container, ServiceContainer) else resolve_dashboard_container()
    mt5_client = resolve_container_dependency(eff_container, "mt5_client", get_dashboard_dependency)
    return await MarketWorkspaceService.get_market_candles(
        symbol=symbol,
        timeframe=timeframe,
        count=count,
        mt5_client=mt5_client,
    )


@market_data_router.get(
    "/api/v1/market/chart-config",
    response_model=ChartConfigBundleResponse,
    tags=["Market Data"],
)
@require_role(Role.VIEWER)
async def get_chart_workspace_config_bundle(
    request: Request,
    session: Any = _DB_SESSION,
) -> dict[str, Any]:
    """Retrieve saved global and per-symbol chart workspace configurations with preset definitions."""
    return await MarketWorkspaceService.get_chart_config_bundle(session=session)


@market_data_router.put(
    "/api/v1/market/chart-config",
    response_model=ChartConfigSaveResponse,
    tags=["Market Data"],
)
@require_role(Role.OPERATOR)
async def save_chart_workspace_config(
    payload: ChartConfigSaveRequest,
    request: Request,
    session: Any = _DB_SESSION,
) -> dict[str, Any]:
    """Save or update chart workspace configuration at global or per-symbol scope."""
    return await MarketWorkspaceService.save_chart_config(
        scope=payload.scope,
        symbol=payload.symbol,
        config=payload.config,
        session=session,
    )


@market_data_router.delete(
    "/api/v1/market/chart-config/{symbol}",
    response_model=ChartConfigDeleteResponse,
    tags=["Market Data"],
)
@require_role(Role.OPERATOR)
async def delete_chart_workspace_override(
    symbol: str,
    request: Request,
    session: Any = _DB_SESSION,
) -> dict[str, Any]:
    """Remove symbol-specific chart workspace layout override to revert to global layout."""
    return await MarketWorkspaceService.delete_chart_config(symbol=symbol, session=session)


@market_data_router.get(
    "/api/v1/market/chart-workspace/{symbol}",
    response_model=ChartWorkspaceResponse,
    tags=["Market Data"],
)
@require_role(Role.VIEWER)
async def get_chart_workspace(
    symbol: str,
    request: Request,
    timeframe: Optional[str] = Query(default=None, description="Timeframe e.g. M15, H1, H4, D1"),
    count: int = Query(default=250, ge=10, le=1000),
    session: Any = _DB_SESSION,
    container: ServiceContainer = _CONTAINER_DEP,
) -> dict[str, Any]:
    """
    Unified institutional chart workspace payload combining candles, technical indicator series,
    pivot points, alignment summary, SMC market structures, active positions, and AI proposals.
    """
    eff_container = container if isinstance(container, ServiceContainer) else resolve_dashboard_container()
    mt5_client = resolve_container_dependency(eff_container, "mt5_client", get_dashboard_dependency)
    try:
        return await MarketWorkspaceService.get_chart_workspace(
            symbol=symbol,
            timeframe=timeframe,
            count=count,
            mt5_client=mt5_client,
            session=session,
        )
    except ValueError as exc:
        from monika.core.security.log_redactor import redact_sensitive_text

        raise HTTPException(status_code=400, detail=redact_sensitive_text(str(exc))) from exc
