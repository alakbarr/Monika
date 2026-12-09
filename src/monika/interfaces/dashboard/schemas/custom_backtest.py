# ==============================================================================
# File: interfaces/dashboard/schemas/custom_backtest.py
# ==============================================================================

"""Pydantic schemas for Lab Custom Strategies, Validation, Indicators & Analytics (Fase 5)."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from pydantic import Field

from monika.interfaces.dashboard.schemas.system import BaseSchema, ResponseSchema


class IndicatorCatalogItem(ResponseSchema):
    id: str
    label: str
    category: str
    params: Dict[str, Dict[str, Any]] = Field(default_factory=dict)
    default_key: str
    description: str = ""


class IndicatorCatalogResponse(ResponseSchema):
    indicators: List[IndicatorCatalogItem] = Field(default_factory=list)


class CustomStrategyItem(ResponseSchema):
    id: str
    name: str
    description: Optional[str] = None
    mode: str = "visual"
    symbol: str = "XAUUSD"
    timeframe: str = "H1"
    visual_rules: Optional[Dict[str, Any]] = None
    python_code: Optional[str] = None
    compiled_code: Optional[str] = None
    last_validation_status: str = "unvalidated"
    last_validation_error: Optional[str] = None
    last_backtest_run_id: Optional[int] = None
    created_by: str = "user"
    is_active: bool = True
    created_at: Optional[str] = None
    updated_at: Optional[str] = None


class CustomStrategiesListResponse(ResponseSchema):
    strategies: List[CustomStrategyItem] = Field(default_factory=list)


class CustomStrategyUpsertRequest(BaseSchema):
    name: str = Field(..., min_length=1, max_length=120)
    description: Optional[str] = Field(default=None, max_length=2000)
    mode: str = Field(default="visual", pattern="^(visual|python)$")
    symbol: str = Field(default="XAUUSD", min_length=2, max_length=20)
    timeframe: str = Field(default="H1", min_length=2, max_length=10)
    visual_rules: Optional[Dict[str, Any]] = None
    python_code: Optional[str] = None


class CustomStrategyMutationResponse(ResponseSchema):
    status: str = "success"
    strategy: CustomStrategyItem


class CustomStrategyDeleteResponse(ResponseSchema):
    status: str = "deleted"
    strategy_id: str


class StrategyValidateRequest(BaseSchema):
    mode: str = Field(default="visual", pattern="^(visual|python)$")
    visual_rules: Optional[Dict[str, Any]] = None
    python_code: Optional[str] = None
    strategy_id: Optional[str] = None


class StrategyValidateResponse(ResponseSchema):
    valid: bool
    error: Optional[str] = None
    compiled_code: Optional[str] = None


class StrategyAiDraftRequest(BaseSchema):
    prompt: str = Field(..., min_length=5, max_length=2000)
    symbol: str = Field(default="XAUUSD", min_length=2, max_length=20)
    timeframe: str = Field(default="H1", min_length=2, max_length=10)
    mode: str = Field(default="python", pattern="^(visual|python)$")


class StrategyAiDraftResponse(ResponseSchema):
    mode: str
    name: str
    description: str
    symbol: str
    timeframe: str
    visual_rules: Optional[Dict[str, Any]] = None
    python_code: str
    valid: bool
    validation_error: Optional[str] = None
    model_used: str = ""


class CustomBacktestAnalyticsResponse(ResponseSchema):
    run_id: int
    custom_strategy_id: Optional[str] = None
    custom_strategy_name: Optional[str] = None
    symbol: Optional[str] = None
    timeframe: Optional[str] = None
    equity_curve: List[Dict[str, Any]] = Field(default_factory=list)
    monte_carlo: Dict[str, Any] = Field(default_factory=dict)
    cscv_pbo: Dict[str, Any] = Field(default_factory=dict)
    tearsheet: Dict[str, Any] = Field(default_factory=dict)


class BenchmarkApplyWinnerRequest(BaseSchema):
    task_role: str = Field(..., min_length=2, max_length=80)
    model_id: str = Field(..., min_length=2, max_length=160)
    reason: Optional[str] = Field(default="Applied benchmark winner from LLM Benchmark Lab", max_length=255)


__all__ = [
    "BenchmarkApplyWinnerRequest",
    "CustomBacktestAnalyticsResponse",
    "CustomStrategiesListResponse",
    "CustomStrategyDeleteResponse",
    "CustomStrategyItem",
    "CustomStrategyMutationResponse",
    "CustomStrategyUpsertRequest",
    "IndicatorCatalogItem",
    "IndicatorCatalogResponse",
    "StrategyAiDraftRequest",
    "StrategyAiDraftResponse",
    "StrategyValidateRequest",
    "StrategyValidateResponse",
]
