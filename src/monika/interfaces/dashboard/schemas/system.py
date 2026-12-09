# ==============================================================================
# File: interfaces/dashboard/schemas/system.py
# Description: System, Health, Auth, Sessions, Uploads, MCP, Setup & Gateway Schemas
# ==============================================================================

from __future__ import annotations

from collections.abc import Mapping
from datetime import date, datetime, timezone
import math
from numbers import Real
from types import UnionType
from typing import Any, Dict, List, Literal, Optional, Union, get_args, get_origin

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from pydantic_core import PydanticUndefined

from monika.core.serialization import finite_float_or_none, normalize_brief_structured_dict


class BaseSchema(BaseModel):
    """Base schema with fail-closed explicit fields and camel/snake population."""

    model_config = ConfigDict(extra="ignore", populate_by_name=True)


def _annotation_allows_none(ann: Any) -> bool:
    if ann is Any or ann is type(None):
        return True
    origin = get_origin(ann)
    if origin is Union or origin is UnionType:
        return any(_annotation_allows_none(arg) for arg in get_args(ann))
    return False


class ResponseSchema(BaseSchema):
    """
    Defensive response schema for API outputs.

    Coerces ``None`` onto non-nullable defaulted fields, sanitizes non-finite real floats
    (``NaN``/``Inf``/NumPy floats), and converts ``date``/``datetime`` values onto ISO strings.
    """

    @model_validator(mode="before")
    @classmethod
    def _normalize_response_fields(cls, data: Any) -> Any:
        if not isinstance(data, Mapping):
            return data
        mut: Optional[Dict[str, Any]] = None
        for fname, finfo in cls.model_fields.items():
            key_in = fname if fname in data else (finfo.alias if finfo.alias and finfo.alias in data else None)
            if key_in is None:
                continue
            val = data[key_in]
            allows_none = _annotation_allows_none(finfo.annotation)
            has_default = finfo.default is not PydanticUndefined or finfo.default_factory is not None

            if val is None and not allows_none and has_default:
                if mut is None:
                    mut = dict(data)
                mut[key_in] = finfo.get_default(call_default_factory=True)
            elif isinstance(val, Real) and not isinstance(val, (bool, int)) and not math.isfinite(float(val)):
                if mut is None:
                    mut = dict(data)
                if allows_none:
                    mut[key_in] = None
                elif has_default:
                    mut[key_in] = finfo.get_default(call_default_factory=True)
                elif finfo.annotation is float:
                    mut[key_in] = 0.0
            elif isinstance(val, date) and finfo.annotation in (str, Optional[str]):
                if mut is None:
                    mut = dict(data)
                mut[key_in] = val.isoformat()
        return mut if mut is not None else data


class PingResponse(ResponseSchema):
    status: str = Field(default="pong")
    timestamp: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


class ActionStatusResponse(ResponseSchema):
    status: str = Field(..., description="Action outcome: ok, success, error, or killed")
    message: str = Field(default="", description="Descriptive outcome message")
    details: Optional[Dict[str, Any]] = Field(default=None, description="Optional extra execution details")


class AuthRoleResponse(ResponseSchema):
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


class LocalSessionResponse(ResponseSchema):
    status: str = Field(default="ok")
    role: str = Field(default="admin")
    mode: str = Field(default="local_boot_token")


class HealthDiagnostics(ResponseSchema):
    python_version: str = ""
    disk_usage_gb: Optional[float] = None
    memory_usage_mb: Optional[float] = None
    active_threads: int = 0
    active_tasks: int = 0


class LLMQuotaSlot(ResponseSchema):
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


class LLMQuotaPoolSummary(ResponseSchema):
    provider: str = ""
    total_keys: int = 0
    healthy_keys: int = 0
    forbidden_keys: int = 0
    forbidden_key_ids: List[str] = Field(default_factory=list)
    date_pt: str = ""
    reset_tz: str = "America/Los_Angeles"
    seconds_until_reset_pt: float = 0.0


class DataFreshnessSummary(ResponseSchema):
    news_hours_old: Optional[float] = None
    calendar_hours_old: Optional[float] = None
    vix_days_old: Optional[int] = None
    cot_days_old: Optional[int] = None


class HealthStatusResponse(ResponseSchema):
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


class LLMQuotaResponse(ResponseSchema):
    active_providers: List[str] = Field(default_factory=list)
    providers: Dict[str, Dict[str, Any]] = Field(default_factory=dict)
    slots: Dict[str, LLMQuotaSlot] = Field(default_factory=dict)
    models: Dict[str, LLMQuotaSlot] = Field(default_factory=dict)
    pool: Optional[LLMQuotaPoolSummary] = None
    timestamp: str


class AntigravityProfileStatusItem(ResponseSchema):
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


class AntigravityProfilesResponse(ResponseSchema):
    bridge_running: bool = False
    bridge_healthy: bool = False
    bridge_version: Optional[str] = None
    default_profile: str = "default"
    profiles: List[AntigravityProfileStatusItem] = Field(default_factory=list)
    timestamp: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


class SystemLogLineItem(ResponseSchema):
    level: str = "INFO"
    line: str = ""


class SystemLogsResponse(ResponseSchema):
    file: Optional[str] = None
    available_files: List[str] = Field(default_factory=list)
    total_lines: int = 0
    lines: List[SystemLogLineItem] = Field(default_factory=list)
    min_level: Optional[str] = None


class VixDataPoint(ResponseSchema):
    date: Optional[str] = None
    close: Optional[float] = None


class BriefStructuredPayload(ResponseSchema):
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

    @model_validator(mode="before")
    @classmethod
    def _normalize_brief_payload(cls, data: Any) -> Any:
        if not isinstance(data, Mapping):
            return data
        normalized = normalize_brief_structured_dict(dict(data))
        return normalized if normalized is not None else {}


class BriefItem(ResponseSchema):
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

    @field_validator("structured", mode="before")
    @classmethod
    def _coerce_structured(cls, value: Any) -> Any:
        return normalize_brief_structured_dict(value)

    @field_validator("confidence", mode="before")
    @classmethod
    def _coerce_confidence(cls, value: Any) -> Any:
        return finite_float_or_none(value)


class BriefResponse(ResponseSchema):
    brief: Optional[BriefItem] = None


class BriefHistoryResponse(ResponseSchema):
    total: int = 0
    items: List[BriefItem] = Field(default_factory=list)


class BriefRefreshResponse(ResponseSchema):
    status: str
    brief_id: Optional[int] = None
    message: Optional[str] = None
    skipped: bool = False
    reason: Optional[str] = None


class WsTicketResponse(ResponseSchema):
    status: str = "success"
    ticket: str
    expires_in_seconds: int = 30
    role: str = "viewer"
    web_pty_enabled: bool = False


class ConversationSessionItem(ResponseSchema):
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


class SessionMutationResponse(ResponseSchema):
    status: str = "success"
    session_id: str
    title: Optional[str] = None
    deleted_messages: int = 0
    message: str = ""


class ConversationMessageItem(ResponseSchema):
    id: int
    session_id: Optional[str] = None
    role: str
    message: str
    timestamp: Optional[str] = None


class UploadRefResponse(ResponseSchema):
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


class McpToolsResponse(ResponseSchema):
    tools: List[Dict[str, Any]] = Field(default_factory=list)
    count: int = 0


class McpMessageResponse(ResponseSchema):
    jsonrpc: str = "2.0"
    id: Optional[Any] = None
    result: Optional[Any] = None
    error: Optional[Dict[str, Any]] = None


class SetupSubmitResponse(ResponseSchema):
    status: str
    message: str
    profile: Optional[str] = None
    db: Optional[str] = None
    closed_trades: Optional[int] = None
    win_rate_pct: Optional[float] = None
