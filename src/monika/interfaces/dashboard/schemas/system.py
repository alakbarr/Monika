# ==============================================================================
# File: interfaces/dashboard/schemas/system.py
# Description: System, Health, Auth, Sessions, Uploads, MCP, Setup & Gateway Schemas
# ==============================================================================

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field


class BaseSchema(BaseModel):
    """Base schema with fail-closed explicit fields and camel/snake population."""

    model_config = ConfigDict(extra="ignore", populate_by_name=True)


class PingResponse(BaseSchema):
    status: str = Field(default="pong")
    timestamp: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


class ActionStatusResponse(BaseSchema):
    status: str = Field(..., description="Action outcome: ok, success, error, or killed")
    message: str = Field(default="", description="Descriptive outcome message")
    details: Optional[Dict[str, Any]] = Field(default=None, description="Optional extra execution details")


class AuthRoleResponse(BaseSchema):
    role: str = Field(default="viewer", description="Effective RBAC role (including Safe-Mode cap)")
    authenticated_role: Optional[str] = Field(default=None, description="Underlying authenticated role")
    safe_mode: bool = Field(default=False, description="True when server-side Safe-Mode cap is active")
    authenticated: bool = Field(default=False)
    is_localhost: bool = Field(default=False)
    username: Optional[str] = Field(default=None)


class SafeModeRequest(BaseSchema):
    target_role: Literal["viewer", "operator"] = Field(..., description="Downgrade-only session role cap")


class ElevateRoleRequest(BaseSchema):
    token: Optional[str] = Field(default=None, description="Admin API key or local boot token")
    pin: Optional[str] = Field(default=None, description="Optional configured DASHBOARD_ELEVATE_PIN")


class LocalSessionResponse(BaseSchema):
    status: str = Field(default="ok")
    role: str = Field(default="admin")
    mode: str = Field(default="local_boot_token")


class HealthDiagnostics(BaseSchema):
    python_version: str = ""
    disk_usage_gb: Optional[float] = None
    memory_usage_mb: Optional[float] = None
    active_threads: int = 0
    active_tasks: int = 0


class LLMQuotaSlot(BaseSchema):
    provider: str = ""
    tier: str = ""
    used: int = 0
    remaining: int = 0
    max_rpd: int = 0
    pct_used: Optional[float] = None
    total_keys: Optional[int] = None
    healthy_keys: Optional[int] = None
    forbidden_keys: Optional[int] = None
    reset_tz: Optional[str] = None
    seconds_until_reset_pt: Optional[float] = None


class LLMQuotaPoolSummary(BaseSchema):
    provider: str = ""
    total_keys: int = 0
    healthy_keys: int = 0
    forbidden_keys: int = 0
    forbidden_key_ids: List[str] = Field(default_factory=list)
    date_pt: str = ""
    reset_tz: str = "America/Los_Angeles"
    seconds_until_reset_pt: float = 0.0


class DataFreshnessSummary(BaseSchema):
    news_hours_old: Optional[float] = None
    calendar_hours_old: Optional[float] = None
    vix_days_old: Optional[int] = None
    cot_days_old: Optional[int] = None


class HealthStatusResponse(BaseSchema):
    status: str = Field(default="degraded")
    uptime_seconds: float = Field(default=0.0)
    db_connected: bool = Field(default=False)
    mt5_connected: bool = Field(default=False)
    heartbeat_age_seconds: Optional[float] = None
    last_scraper_run: Optional[str] = None
    last_analysis_cycle: Optional[str] = None
    llm_api_available: bool = Field(default=False)
    active_llm_providers: List[str] = Field(default_factory=list)
    llm_quota: Dict[str, Any] = Field(default_factory=dict)
    data_freshness: Optional[DataFreshnessSummary] = None
    api_cost_ytd_usd: Optional[float] = None
    dead_letter_count: int = Field(default=0)
    timestamp: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    diagnostics: Optional[HealthDiagnostics] = None


class LLMQuotaResponse(BaseSchema):
    active_providers: List[str] = Field(default_factory=list)
    providers: Dict[str, Dict[str, Any]] = Field(default_factory=dict)
    slots: Dict[str, LLMQuotaSlot] = Field(default_factory=dict)
    models: Dict[str, LLMQuotaSlot] = Field(default_factory=dict)
    pool: Optional[LLMQuotaPoolSummary] = None
    timestamp: str


class AntigravityProfileStatusItem(BaseSchema):
    profile_id: str
    auth_method: str = "oauth-personal"
    storage_mode: str = "isolated_file"
    enabled: bool = True
    healthy: bool = False
    authenticated: bool = False
    auth_halted: bool = False
    tier: Optional[str] = None
    active_sessions: int = 0
    max_concurrent: int = 2
    cooldown_remaining: float = 0.0
    message: str = ""


class AntigravityProfilesResponse(BaseSchema):
    bridge_running: bool = False
    bridge_healthy: bool = False
    bridge_version: Optional[str] = None
    default_profile: str = "default"
    profiles: List[AntigravityProfileStatusItem] = Field(default_factory=list)
    timestamp: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


class SystemLogLineItem(BaseSchema):
    level: str = "INFO"
    line: str = ""


class SystemLogsResponse(BaseSchema):
    file: Optional[str] = None
    available_files: List[str] = Field(default_factory=list)
    total_lines: int = 0
    lines: List[SystemLogLineItem] = Field(default_factory=list)
    min_level: Optional[str] = None


class VixDataPoint(BaseSchema):
    date: Optional[str] = None
    close: Optional[float] = None


class BriefStructuredPayload(BaseSchema):
    model_config = ConfigDict(extra="allow", populate_by_name=True)

    macro_narrative: Optional[str] = None
    currency_bias: Dict[str, str] = Field(default_factory=dict)
    key_upcoming_risks: List[Dict[str, Any]] = Field(default_factory=list)
    risk_sentiment: Optional[str] = None
    confidence: Optional[float] = None
    yield_curve_regime: Optional[str] = None
    systemic_liquidity_trend: Optional[str] = None
    key_data_points_used: Optional[Dict[str, Any]] = None
    priced_in_assessment: Optional[Any] = None
    contrarian_opportunities: Optional[Any] = None
    cross_asset_confirmations: Optional[Any] = None


class BriefItem(BaseSchema):
    id: int
    generated_at: Optional[str] = None
    valid_until: Optional[str] = None
    content_markdown: str = ""
    structured: Optional[BriefStructuredPayload] = None
    confidence: Optional[float] = None
    risk_sentiment: Optional[str] = None
    debate_bull_thesis: Optional[str] = None
    debate_bear_thesis: Optional[str] = None
    debate_winner: Optional[str] = None


class BriefResponse(BaseSchema):
    brief: Optional[BriefItem] = None


class BriefHistoryResponse(BaseSchema):
    total: int = 0
    items: List[BriefItem] = Field(default_factory=list)


class BriefRefreshResponse(BaseSchema):
    status: str
    brief_id: Optional[int] = None
    message: Optional[str] = None
    skipped: bool = False
    reason: Optional[str] = None


class WsTicketResponse(BaseSchema):
    status: str = "success"
    ticket: str
    expires_in_seconds: int = 30
    role: str = "viewer"
    web_pty_enabled: bool = False


class ConversationSessionItem(BaseSchema):
    session_id: str
    source: str
    channel: Optional[str] = None
    title: Optional[str] = None
    message_count: int = 0
    last_active: Optional[str] = None
    first_active: Optional[str] = None
    last_message: str = ""
    last_role: Optional[str] = None


class SessionRenameRequest(BaseSchema):
    title: str = Field(..., min_length=1, max_length=120)


class SessionMutationResponse(BaseSchema):
    status: str = "success"
    session_id: str
    title: Optional[str] = None
    deleted_messages: int = 0
    message: str = ""


class ConversationMessageItem(BaseSchema):
    id: int
    session_id: Optional[str] = None
    role: str
    message: str
    timestamp: Optional[str] = None


class UploadRefResponse(BaseSchema):
    upload_id: str
    locator: str
    mime_type: str
    bytes_total: int
    width: int
    height: int
    sha256: str
    kind: Literal["image", "document"] = "image"
    filename: Optional[str] = None
    meta_label: Optional[str] = None
    extracted_text: Optional[str] = None


class McpToolsResponse(BaseSchema):
    tools: List[Dict[str, Any]] = Field(default_factory=list)
    count: int = 0


class McpMessageResponse(BaseSchema):
    jsonrpc: str = "2.0"
    id: Optional[Any] = None
    result: Optional[Any] = None
    error: Optional[Dict[str, Any]] = None


class SetupSubmitResponse(BaseSchema):
    status: str
    message: str
    profile: Optional[str] = None
    db: Optional[str] = None
    closed_trades: Optional[int] = None
    win_rate_pct: Optional[float] = None
