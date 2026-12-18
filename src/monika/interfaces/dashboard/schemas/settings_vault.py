# ==============================================================================
# File: interfaces/dashboard/schemas/settings_vault.py
# Description: Pydantic Schemas for Budget/Rate-Limiters, Model Test, MCP Clients & Vault
# ==============================================================================

from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional

from pydantic import Field

from monika.interfaces.dashboard.schemas.system import BaseSchema, ResponseSchema


class ModelTestRequest(BaseSchema):
    model_id: str = Field(..., min_length=1, max_length=160)
    timeout_seconds: float = Field(default=15.0, ge=2.0, le=60.0)


class ModelTestResponse(ResponseSchema):
    status: str = "success"
    ok: bool = False
    model_id: str
    provider: str = ""
    latency_ms: float = 0.0
    preview: Optional[str] = None
    error: Optional[str] = None


class CostBucketLimitsItem(ResponseSchema):
    enforce: bool = True
    daily_budget_usd: Optional[float] = Field(default=None, ge=0.0)
    weekly_budget_usd: Optional[float] = Field(default=None, ge=0.0)
    monthly_budget_usd: Optional[float] = Field(default=None, ge=0.0)


class ProviderRateLimitItem(ResponseSchema):
    provider: str
    enabled: bool = True
    hot_path_max_wait_seconds: Optional[float] = Field(default=None, ge=0.0, le=300.0)
    interactive_max_wait_seconds: Optional[float] = Field(default=None, ge=0.0, le=300.0)
    normal_max_wait_seconds: Optional[float] = Field(default=None, ge=0.0, le=600.0)
    max_concurrent_per_key: Optional[int] = Field(default=None, ge=1, le=32)
    tpm_safety_factor: Optional[float] = Field(default=None, ge=0.1, le=1.0)
    window_seconds: Optional[float] = Field(default=None, ge=10.0, le=300.0)
    rpd_alert_threshold_pct: Optional[float] = Field(default=None, ge=0.0, le=100.0)


class BudgetAndLimitsResponse(ResponseSchema):
    status: str = "success"
    enforce: bool = True
    daily_budget_usd: Optional[float] = None
    weekly_budget_usd: Optional[float] = None
    monthly_budget_usd: Optional[float] = None
    alert_threshold_pct: float = 80.0
    daily_token_budget: Optional[int] = None
    daily_anthropic_limit: int = 0
    daily_gemini_limit: int = 0
    daily_token_limit: int = 0
    cycle_budget: Dict[str, Any] = Field(default_factory=dict)
    buckets: Dict[str, CostBucketLimitsItem] = Field(default_factory=dict)
    provider_rate_limits: Dict[str, ProviderRateLimitItem] = Field(default_factory=dict)
    live_status: Dict[str, Any] = Field(default_factory=dict)


class BudgetAndLimitsUpdateRequest(BaseSchema):
    enforce: Optional[bool] = None
    daily_budget_usd: Optional[float] = Field(default=None, ge=0.0)
    weekly_budget_usd: Optional[float] = Field(default=None, ge=0.0)
    monthly_budget_usd: Optional[float] = Field(default=None, ge=0.0)
    alert_threshold_pct: Optional[float] = Field(default=None, ge=0.0, le=100.0)
    daily_token_budget: Optional[int] = Field(default=None, ge=0)
    daily_anthropic_limit: Optional[int] = Field(default=None, ge=0)
    daily_gemini_limit: Optional[int] = Field(default=None, ge=0)
    daily_token_limit: Optional[int] = Field(default=None, ge=0)
    cycle_budget: Optional[Dict[str, Any]] = None
    buckets: Optional[Dict[str, CostBucketLimitsItem]] = None
    provider_rate_limits: Optional[Dict[str, Dict[str, Any]]] = None
    reason: Optional[str] = Field(default="Budget & rate limits updated via Dashboard")


class BudgetClearPauseRequest(BaseSchema):
    bucket: Optional[Literal["trading", "general", "autonomous"]] = None
    reason: Optional[str] = Field(default="Budget pause cleared via Dashboard")


class McpClientServerUpsertRequest(BaseSchema):
    name: str = Field(..., min_length=1, max_length=64)
    enabled: bool = True
    transport: Literal["stdio", "sse", "http"] = "stdio"
    command: str = ""
    args: List[str] = Field(default_factory=list)
    env: Optional[Dict[str, str]] = None
    url: Optional[str] = None
    allow_local_mcp: bool = False
    auth_token: Optional[str] = None
    proxy: Optional[str] = None
    timeout_seconds: Optional[float] = Field(default=None, gt=0.0, le=300.0)
    description: str = ""


class McpClientServerItem(ResponseSchema):
    name: str
    enabled: bool = False
    transport: str = "stdio"
    command: str = ""
    args: List[str] = Field(default_factory=list)
    env: Dict[str, str] = Field(default_factory=dict)
    url: Optional[str] = None
    allow_local_mcp: bool = False
    has_auth_token: bool = False
    auth_token_masked: Optional[str] = None
    proxy: Optional[str] = None
    timeout_seconds: Optional[float] = None
    description: str = ""
    running: bool = False
    cached_tools_count: int = 0
    cached_tools: List[str] = Field(default_factory=list)


class McpClientsListResponse(ResponseSchema):
    status: str = "success"
    enabled: bool = False
    timeout_seconds: int = 30
    count: int = 0
    servers: List[McpClientServerItem] = Field(default_factory=list)


class McpClientMutationResponse(ResponseSchema):
    status: str = "success"
    name: str
    reloaded: bool = False
    message: str = ""


class McpClientTestResponse(ResponseSchema):
    status: str = "success"
    name: str
    ok: bool = False
    latency_ms: float = 0.0
    tools_count: int = 0
    tools: List[str] = Field(default_factory=list)
    error: Optional[str] = None


class CredentialEnvItem(ResponseSchema):
    key: str
    category: str
    group: str = ""
    label: str = ""
    description: str = ""
    input_kind: Literal["secret", "key_pool", "text", "number"] = "secret"
    doc_url: Optional[str] = None
    is_sensitive: bool = True
    read_only: bool = False
    protection_reason: Optional[str] = None
    is_set: bool = False
    source: str = "unset"
    masked_preview: str = ""


class CredentialEnvListResponse(ResponseSchema):
    status: str = "success"
    count: int = 0
    items: List[CredentialEnvItem] = Field(default_factory=list)
    protected_items: List[CredentialEnvItem] = Field(default_factory=list)


class CredentialEnvUpdateRequest(BaseSchema):
    entries: Dict[str, str] = Field(..., min_length=1)
    reason: Optional[str] = Field(default="Credentials updated via Dashboard")


class CredentialEnvMutationResponse(ResponseSchema):
    status: str = "success"
    updated_keys: List[str] = Field(default_factory=list)
    deleted_keys: List[str] = Field(default_factory=list)
    message: str = ""


class CookieSessionItem(ResponseSchema):
    name: str
    platform: str
    exists: bool = True
    cookie_count: int = 0
    domains: List[str] = Field(default_factory=list)
    quarantined: bool = False
    size_bytes: int = 0
    updated_at: Optional[str] = None


class CookieSessionsListResponse(ResponseSchema):
    status: str = "success"
    count: int = 0
    twitter_health: Dict[str, Any] = Field(default_factory=dict)
    sessions: List[CookieSessionItem] = Field(default_factory=list)


class CookieSessionUploadRequest(BaseSchema):
    name: str = Field(..., min_length=1, max_length=64)
    platform: Literal["twitter", "tradingview"] = "twitter"
    cookies_json: Any
    reason: Optional[str] = Field(default="Session cookies updated via Dashboard")


class CookieSessionActionResponse(ResponseSchema):
    status: str = "success"
    name: str
    cookie_count: int = 0
    domains: List[str] = Field(default_factory=list)
    message: str = ""


class CookieSessionTestResponse(ResponseSchema):
    status: str = "success"
    name: str
    platform: str
    ok: bool = False
    cookie_count: int = 0
    domains: List[str] = Field(default_factory=list)
    quarantined: bool = False
    has_auth_cookies: bool = False
    message: str = ""
