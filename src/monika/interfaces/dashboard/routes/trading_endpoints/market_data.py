# ==============================================================================
# File: interfaces/dashboard/routes/trading_endpoints/market_data.py
# Description: Market candles, structural support/resistance levels, and indicator snapshots
# ==============================================================================

from __future__ import annotations

import logging
from typing import Any, AsyncGenerator, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse

from monika.application.services.market_workspace_service import MarketWorkspaceService
from monika.application.services.onboarding_service import OnboardingService
from monika.application.services.terminal_workspace_service import TerminalWorkspaceService
from monika.core.container import ServiceContainer
from monika.interfaces.dashboard.rbac import Role, require_role
from monika.interfaces.dashboard.routes.common import (
    _CONTAINER_DEP,
    ChartDrawingCreateRequest,
    ChartDrawingUpdateRequest,
    get_dashboard_dependency,
    resolve_container_dependency,
    resolve_dashboard_container,
)
from monika.interfaces.dashboard.schemas import (
    ChartConfigBundleResponse,
    ChartConfigDeleteResponse,
    ChartConfigSaveRequest,
    ChartConfigSaveResponse,
    ChartDrawingListResponse,
    ChartDrawingMutationResponse,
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


@market_data_router.get(
    "/api/v1/market/drawings/{symbol}",
    response_model=ChartDrawingListResponse,
    tags=["Market Data"],
)
@require_role(Role.VIEWER)
async def list_chart_drawings(
    symbol: str,
    request: Request,
    timeframe: Optional[str] = Query(default=None, description="Optional timeframe filter e.g. H1"),
    session: Any = _DB_SESSION,
) -> dict[str, Any]:
    """List persisted chart drawings for a symbol (optionally filtered by timeframe)."""
    return await TerminalWorkspaceService.list_drawings(symbol, timeframe=timeframe, session=session)


@market_data_router.post(
    "/api/v1/market/drawings/{symbol}",
    response_model=ChartDrawingMutationResponse,
    tags=["Market Data"],
)
@require_role(Role.OPERATOR)
async def create_chart_drawing(
    symbol: str,
    payload: ChartDrawingCreateRequest,
    request: Request,
    session: Any = _DB_SESSION,
):
    """Persist a new technical chart drawing (trendline, horizontal, ray, rect, fib, text)."""
    try:
        drawing = await TerminalWorkspaceService.create_drawing(
            symbol=symbol,
            timeframe=payload.timeframe,
            drawing_type=payload.drawing_type,
            points=payload.points,
            style=payload.style,
            label=payload.label,
            session=session,
        )
        await session.commit()
        return {"status": "ok", "drawing": drawing}
    except ValueError as exc:
        return JSONResponse(status_code=422, content={"status": "rejected", "message": str(exc)})


@market_data_router.put(
    "/api/v1/market/drawings/{drawing_id}",
    response_model=ChartDrawingMutationResponse,
    tags=["Market Data"],
)
@require_role(Role.OPERATOR)
async def update_chart_drawing(
    drawing_id: str,
    payload: ChartDrawingUpdateRequest,
    request: Request,
    session: Any = _DB_SESSION,
):
    """Update anchor points, style, label, or timeframe of an existing chart drawing."""
    try:
        drawing = await TerminalWorkspaceService.update_drawing(
            drawing_id,
            points=payload.points,
            style=payload.style,
            label=payload.label,
            timeframe=payload.timeframe,
            session=session,
        )
    except ValueError as exc:
        return JSONResponse(status_code=422, content={"status": "rejected", "message": str(exc)})
    if drawing is None:
        return JSONResponse(status_code=404, content={"status": "error", "message": f"Drawing {drawing_id} not found."})
    await session.commit()
    return {"status": "ok", "drawing": drawing}


@market_data_router.delete(
    "/api/v1/market/drawings/{drawing_id}",
    response_model=ChartDrawingMutationResponse,
    tags=["Market Data"],
)
@require_role(Role.OPERATOR)
async def delete_chart_drawing(
    drawing_id: str,
    request: Request,
    session: Any = _DB_SESSION,
):
    """Delete a persisted chart drawing by ID."""
    deleted = await TerminalWorkspaceService.delete_drawing(drawing_id, session=session)
    if not deleted:
        return JSONResponse(status_code=404, content={"status": "error", "message": f"Drawing {drawing_id} not found."})
    await session.commit()
    return {"status": "ok", "deleted": True, "id": drawing_id}
