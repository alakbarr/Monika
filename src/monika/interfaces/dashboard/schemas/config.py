# ==============================================================================
# File: interfaces/dashboard/schemas/config.py
# Description: Configuration, Strategy Profiles, Plugins, Skills & Harness Schemas
# ==============================================================================

from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional, Union

from pydantic import Field, field_validator

from monika.core.config.strategy_profiles import DEFAULT_AI_ENGINE
from monika.core.serialization import coerce_str_list
from monika.interfaces.dashboard.schemas.system import BaseSchema, ResponseSchema


class ConfigSettingsResponse(ResponseSchema):
    status: str = "success"
    settings: Dict[str, Any] = Field(default_factory=dict)
    raw_yaml: Optional[str] = None
    file_path: Optional[str] = None
    active_profile: Optional[str] = None
    updated_at: Optional[str] = None


class ConfigUpdateResponse(ResponseSchema):
    status: str = "success"
    message: str = "Configuration updated successfully"
    updated_keys: List[str] = Field(default_factory=list)
    backup_path: Optional[str] = None
    timestamped_backup: Optional[str] = None
    reloaded: Optional[bool] = None
    paper_trading_enabled: Optional[bool] = None
    warnings: List[str] = Field(default_factory=list)


class StrategyProfileSchema(ResponseSchema):
    profile_id: str
    label: str
    short_name: str
    description: str
    decision_mode: str
    ai_engine: str = DEFAULT_AI_ENGINE
    expected_trades_per_year: str
    expected_win_rate_pct: str
    expected_cagr_pct: str
    expected_max_dd_pct: str
    risk: Dict[str, Any] = Field(default_factory=dict)
    asset_universe: List[str] = Field(default_factory=list)
    strategies: Dict[str, Any] = Field(default_factory=dict)
    aliases: List[str] = Field(default_factory=list)
    auto_execute_min_confluence: Optional[float] = None
    is_custom: bool = False
    custom_strategy_ids: List[str] = Field(default_factory=list)
    statistical_certification: Optional[Dict[str, Any]] = None


class StrategyProfilesResponse(ResponseSchema):
    status: str = "success"
    active_profile: str
    previous_strategy_profile: Optional[str] = None
    decision_mode: str
    ai_engine: str = DEFAULT_AI_ENGINE
    paper_trading_enabled: bool = True
    risk_percent_per_trade: float = 1.25
    max_risk_amount_usd: Optional[float] = None
    max_portfolio_heat_pct: float = 20.0
    custom_strategy_ids: List[str] = Field(default_factory=list)
    strategies: Dict[str, Any] = Field(default_factory=dict)
    profiles: List[StrategyProfileSchema] = Field(default_factory=list)


class StrategyProfileSelectResponse(ResponseSchema):
    status: str = "success"
    strategy_profile: str
    decision_mode: str
    ai_engine: str = DEFAULT_AI_ENGINE
    paper_trading_enabled: bool = True
    reloaded: bool = False
    message: str = ""


class StrategyProfileRollbackResponse(ResponseSchema):
    status: str = "success"
    rolled_back_to: str
    previous_profile: Optional[str] = None
    paper_trading_enabled: bool = True
    reloaded: bool = False
    message: str = ""


class StrategyToggleResponse(ResponseSchema):
    status: str = "success"
    strategy_id: str
    enabled: bool
    reloaded: bool = False
    message: str = ""


class PluginItem(ResponseSchema):
    id: str
    name: str
    category: str
    version: str
    origin: str
    enabled: bool
    status: str
    status_message: Optional[str] = None
    description: str = ""
    author: Optional[str] = None
    can_uninstall: bool = False
    can_toggle: bool = True


class PluginsResponse(ResponseSchema):
    status: str = "ok"
    count: int = 0
    total: int = 0
    plugins: List[PluginItem] = Field(default_factory=list)


class PluginCatalogItem(ResponseSchema):
    id: str
    name: str
    package: str
    category: str
    version: str
    author: str
    description: str
    default_enabled: bool = False


class PluginCatalogResponse(ResponseSchema):
    status: str = "ok"
    count: int = 0
    catalog: List[PluginCatalogItem] = Field(default_factory=list)


class PluginToggleResponse(ResponseSchema):
    status: str
    message: str = ""
    plugin_id: Optional[str] = None
    enabled: Optional[bool] = None
    plugins: List[PluginItem] = Field(default_factory=list)


class PluginInstallResponse(ResponseSchema):
    status: str
    package_name: str
    output: str = ""
    plugins: List[PluginItem] = Field(default_factory=list)


class SkillCatalogItem(ResponseSchema):
    name: str
    description: str = ""
    category: str = "trading"
    tags: List[str] = Field(default_factory=list)
    markets: List[str] = Field(default_factory=list)
    requires_tools: List[str] = Field(default_factory=list)
    fallback_for_tools: List[str] = Field(default_factory=list)
    is_playbook: bool = False
    is_protected: bool = False
    is_runtime: bool = False
    consumers: List[str] = Field(default_factory=list)

    @field_validator("tags", "markets", "requires_tools", "fallback_for_tools", "consumers", mode="before")
    @classmethod
    def _coerce_str_lists(cls, value: Any) -> List[str]:
        return coerce_str_list(value)


class SkillsCatalogResponse(ResponseSchema):
    skills: List[SkillCatalogItem] = Field(default_factory=list)
    total: int = 0


class CrystallizedSkillItem(ResponseSchema):
    name: str
    file: str
    symbol: str
    description: str = ""
    status: str = "active"
    is_deprecated: bool = False
    deprecation_reason: Optional[str] = None
    win_count: int = 0
    total_trades: int = 0
    win_rate: float = 0.0
    recent_win_rate: Optional[float] = None
    total_pnl_usd: float = 0.0
    avg_confidence: Optional[float] = None
    last_crystallized_at: Optional[str] = None


class CrystallizedSkillsResponse(ResponseSchema):
    skills: List[CrystallizedSkillItem] = Field(default_factory=list)
    total: int = 0


class SkillStatsResponse(ResponseSchema):
    skill_name: str
    times_triggered: int = 0
    wins_count: int = 0
    losses_count: int = 0
    total_pnl: float = 0.0
    win_rate: float = 0.0
    recent_win_rate: Optional[float] = None
    recent_outcomes: List[bool] = Field(default_factory=list)
    status: str = "active"
    deprecation_reason: Optional[str] = None
    updated_at: Optional[str] = None


class SkillActionResponse(ResponseSchema):
    status: str = "ok"
    message: Optional[str] = None
    skill_name: Optional[str] = None
    success: Optional[bool] = None
    pruned: Optional[List[str]] = None
    pruned_skills: Optional[List[str]] = None
    pruned_count: Optional[int] = None
    new_skills: Optional[List[Union[str, Dict[str, Any]]]] = None
    deprecated: Optional[str] = None
    crystallized: Optional[List[str]] = None
    count: Optional[int] = None
    details: Optional[Dict[str, Any]] = None


class QuantTearsheetResponse(ResponseSchema):
    initial_equity: float
    final_equity: float
    total_net_pnl: float
    total_return_pct: float
    annualized_return_pct: float
    annualized_sharpe: float
    annualized_sortino: float
    calmar_ratio: float
    gain_to_pain_ratio: float
    max_drawdown_pct: float
    current_drawdown_pct: float
    total_trades: int
    winning_trades: int
    losing_trades: int
    win_rate_pct: float
    profit_factor: float
    payoff_ratio: float
    expectancy_r: float
    expectancy_usd: float
    generated_at: str


class HarnessTreeResponse(ResponseSchema):
    status: str = "healthy"
    surface_name: str
    total_components: int = 0
    always_on_chars: int = 0
    always_on_max_chars: int = 0
    components: List[Dict[str, Any]] = Field(default_factory=list)


class HarnessLibraryResponse(ResponseSchema):
    total_domains: int = 0
    domains: List[Dict[str, Any]] = Field(default_factory=list)


class HarnessCycleResponse(ResponseSchema):
    run_id: str
    domain: str
    chosen_candidate: str
    chosen_is_base: bool = False
    composite_score: float = 0.0
    why: str = ""
    was_modified: bool = False
    experience_recorded: bool = False
    summary: Optional[Any] = None


class ModelCatalogEntryItem(ResponseSchema):
    model_id: str
    provider: str = "openai"
    model_name: Optional[str] = None
    wire_model: Optional[str] = None
    display_name: Optional[str] = None
    context_window: Optional[int] = None
    max_output_tokens: Optional[int] = None
    supports_tool_calling: bool = True
    supports_caching: bool = False
    supports_vision: bool = False
    supports_structured_output: bool = True
    supports_json_mode: bool = True
    supports_streaming: bool = True
    cost_tier: Optional[str] = None
    default_thinking: Optional[str] = None
    deprecated: bool = False
    status: str = "active"
    source: str = "seed"
    tier1_corroborated: bool = False
    base_url: Optional[str] = None
    api_key_env: Optional[str] = None
    protocol: Optional[str] = None
    aliases: List[str] = Field(default_factory=list)
    tags: List[str] = Field(default_factory=list)
    pricing: Optional[Dict[str, Any]] = None
    reasoning: Optional[Dict[str, Any]] = None
    capabilities: Optional[Dict[str, Any]] = None
    rate_limits: Optional[Dict[str, Any]] = None
    extra_headers: Dict[str, str] = Field(default_factory=dict)
    extra_body: Dict[str, Any] = Field(default_factory=dict)
    custom: bool = False
    in_use_by: List[str] = Field(default_factory=list)


class ModelCatalogResponse(ResponseSchema):
    status: str = "success"
    count: int = 0
    providers: List[str] = Field(default_factory=list)
    models: List[ModelCatalogEntryItem] = Field(default_factory=list)


class CustomModelCreateRequest(BaseSchema):
    model_id: str = Field(..., min_length=1, max_length=160)
    provider: str = Field(..., min_length=1, max_length=64)
    model_name: Optional[str] = Field(default=None, max_length=256)
    wire_model: Optional[str] = Field(default=None, max_length=256)
    display_name: Optional[str] = Field(default=None, max_length=160)
    context_window: Optional[int] = Field(default=128000, ge=1024, le=10_000_000)
    max_output_tokens: Optional[int] = Field(default=None, ge=64, le=2_000_000)
    supports_tool_calling: bool = True
    supports_caching: bool = False
    supports_vision: bool = False
    supports_structured_output: Optional[bool] = None
    supports_json_mode: Optional[bool] = None
    supports_streaming: Optional[bool] = None
    cost_tier: Optional[str] = Field(default="standard", max_length=32)
    default_thinking: Optional[str] = Field(default=None, max_length=32)
    reasoning_style: Optional[str] = Field(default=None, max_length=32)
    reasoning_levels: Optional[List[str]] = None
    wire_dialect: Optional[str] = Field(default=None, max_length=64)
    input_per_1m: Optional[float] = Field(default=None, ge=0.0)
    output_per_1m: Optional[float] = Field(default=None, ge=0.0)
    cached_read_per_1m: Optional[float] = Field(default=None, ge=0.0)
    is_free: Optional[bool] = None
    free_tier_eligible: Optional[bool] = None
    billing_mode: Optional[str] = Field(default=None, max_length=32)
    deprecated: bool = False
    status: Optional[str] = Field(default=None, max_length=32)
    base_url: Optional[str] = Field(default=None, max_length=512)
    api_key_env: Optional[str] = Field(default=None, max_length=128)
    protocol: Optional[str] = Field(default=None, max_length=64)
    aliases: Optional[List[str]] = None
    tags: Optional[List[str]] = None
    extra_headers: Optional[Dict[str, str]] = None
    extra_body: Optional[Dict[str, Any]] = None
    rate_limits: Optional[Dict[str, Any]] = None


class ModelUpdateRequest(BaseSchema):
    provider: Optional[str] = Field(default=None, min_length=1, max_length=64)
    model_name: Optional[str] = Field(default=None, max_length=256)
    wire_model: Optional[str] = Field(default=None, max_length=256)
    display_name: Optional[str] = Field(default=None, max_length=160)
    context_window: Optional[int] = Field(default=None, ge=1024, le=10_000_000)
    max_output_tokens: Optional[int] = Field(default=None, ge=64, le=2_000_000)
    supports_tool_calling: Optional[bool] = None
    supports_caching: Optional[bool] = None
    supports_vision: Optional[bool] = None
    supports_structured_output: Optional[bool] = None
    supports_json_mode: Optional[bool] = None
    supports_streaming: Optional[bool] = None
    cost_tier: Optional[str] = Field(default=None, max_length=32)
    default_thinking: Optional[str] = Field(default=None, max_length=32)
    reasoning_style: Optional[str] = Field(default=None, max_length=32)
    reasoning_levels: Optional[List[str]] = None
    wire_dialect: Optional[str] = Field(default=None, max_length=64)
    input_per_1m: Optional[float] = Field(default=None, ge=0.0)
    output_per_1m: Optional[float] = Field(default=None, ge=0.0)
    cached_read_per_1m: Optional[float] = Field(default=None, ge=0.0)
    is_free: Optional[bool] = None
    free_tier_eligible: Optional[bool] = None
    billing_mode: Optional[str] = Field(default=None, max_length=32)
    deprecated: Optional[bool] = None
    status: Optional[str] = Field(default=None, max_length=32)
    base_url: Optional[str] = Field(default=None, max_length=512)
    api_key_env: Optional[str] = Field(default=None, max_length=128)
    protocol: Optional[str] = Field(default=None, max_length=64)
    aliases: Optional[List[str]] = None
    tags: Optional[List[str]] = None
    extra_headers: Optional[Dict[str, str]] = None
    extra_body: Optional[Dict[str, Any]] = None
    rate_limits: Optional[Dict[str, Any]] = None


class ModelCatalogMutationResponse(ResponseSchema):
    status: str = "success"
    model_id: str
    message: str = ""
    reloaded: bool = False
    replaced_with: Optional[str] = None
    updated_references: List[Dict[str, str]] = Field(default_factory=list)


class ModelDiscoveryEntryItem(ResponseSchema):
    id: str
    provider: str
    wire_model: str
    display_name: Optional[str] = None
    context_window: int = 32768
    max_output_tokens: int = 4096
    supports_tool_calling: bool = True
    supports_vision: bool = False
    supports_caching: bool = False
    supports_structured_output: bool = True
    input_per_1m: float = 0.0
    output_per_1m: float = 0.0
    is_free: bool = False
    free_tier_eligible: bool = False
    billing_mode: str = "per_token"
    already_in_catalog: bool = False
    deprecated: bool = False
    wire_dialect: Optional[str] = None
    reasoning_style: Optional[str] = None
    source_kind: str = "http_probe"


class ProviderDiscoveryStatusItem(ResponseSchema):
    provider_id: str
    status: str = "ok"
    error: Optional[str] = None
    fetched_at: Optional[str] = None
    model_count: int = 0
    models: List[ModelDiscoveryEntryItem] = Field(default_factory=list)


class ModelDiscoveryResponse(ResponseSchema):
    status: str = "success"
    discovery_version: int = 0
    total_discovered: int = 0
    providers: Dict[str, ProviderDiscoveryStatusItem] = Field(default_factory=dict)
    diff_summary: Dict[str, Any] = Field(default_factory=dict)


class ModelDiscoverTriggerRequest(BaseSchema):
    provider_ids: Optional[List[str]] = None
    include_cli: bool = True
    timeout_seconds: float = Field(default=15.0, ge=1.0, le=120.0)


class ModelImportRequest(BaseSchema):
    model_ids: List[str] = Field(default_factory=list)
    models: List[CustomModelCreateRequest] = Field(default_factory=list)
    provider_id: Optional[str] = Field(default=None, max_length=64)


class ModelImportResponse(ResponseSchema):
    status: str = "success"
    imported: List[str] = Field(default_factory=list)
    skipped: List[str] = Field(default_factory=list)
    errors: List[Dict[str, str]] = Field(default_factory=list)
    count: int = 0
    reloaded: bool = False


class ProviderSpecItem(ResponseSchema):
    id: str
    display_name: str
    kind: str = "direct"
    protocol: str = "openai_chat"
    api_style: str = "openai_compatible"
    enabled: bool = True
    base_url: Optional[str] = None
    base_url_env: Optional[str] = None
    allow_local_endpoint: bool = False
    auth_mode: str = "api_key"
    api_key_env: Optional[str] = None
    fallback_api_key_envs: List[str] = Field(default_factory=list)
    api_key_rotation: bool = False
    prefixes: List[str] = Field(default_factory=list)
    probe_model: Optional[str] = None
    model_aliases: Dict[str, str] = Field(default_factory=dict)
    default_headers: Dict[str, str] = Field(default_factory=dict)
    timeout_seconds: float = 180.0
    max_retries: int = 0
    max_concurrent: Optional[int] = None
    default_context_window: int = 32768
    default_max_output_tokens: int = 4096
    streaming: Dict[str, Any] = Field(default_factory=dict)
    rate_limits: Optional[Dict[str, Any]] = None
    features: Dict[str, bool] = Field(default_factory=dict)
    discovery: Dict[str, Any] = Field(default_factory=dict)
    plan: Optional[str] = None
    transport: Optional[str] = None
    cli_path: Optional[str] = None
    zdr_only: Optional[bool] = None
    profiles: Dict[str, Dict[str, Any]] = Field(default_factory=dict)
    model_count: int = 0
    discovery_status: Optional[str] = None
    discovered_count: int = 0
    in_use_by: List[str] = Field(default_factory=list)


class ProviderListResponse(ResponseSchema):
    status: str = "success"
    count: int = 0
    providers: List[ProviderSpecItem] = Field(default_factory=list)


class ProviderDetailResponse(ResponseSchema):
    status: str = "success"
    provider: ProviderSpecItem


class ProviderUpsertRequest(BaseSchema):
    id: Optional[str] = Field(default=None, min_length=1, max_length=48)
    display_name: Optional[str] = Field(default=None, min_length=1, max_length=120)
    kind: Optional[str] = Field(default=None, max_length=32)
    protocol: Optional[str] = Field(default=None, max_length=64)
    api_style: Optional[str] = Field(default=None, max_length=64)
    enabled: Optional[bool] = None
    base_url: Optional[str] = Field(default=None, max_length=512)
    base_url_env: Optional[str] = Field(default=None, max_length=64)
    allow_local_endpoint: Optional[bool] = None
    auth_mode: Optional[str] = Field(default=None, max_length=32)
    api_key_env: Optional[str] = Field(default=None, max_length=128)
    fallback_api_key_envs: Optional[List[str]] = None
    api_key_rotation: Optional[bool] = None
    prefixes: Optional[List[str]] = None
    probe_model: Optional[str] = Field(default=None, max_length=160)
    model_aliases: Optional[Dict[str, str]] = None
    default_headers: Optional[Dict[str, str]] = None
    timeout_seconds: Optional[float] = Field(default=None, ge=1.0, le=3600.0)
    max_retries: Optional[int] = Field(default=None, ge=0, le=10)
    max_concurrent: Optional[int] = Field(default=None, ge=1, le=256)
    default_context_window: Optional[int] = Field(default=None, ge=1024, le=10_000_000)
    default_max_output_tokens: Optional[int] = Field(default=None, ge=64, le=2_000_000)
    streaming: Optional[Dict[str, Any]] = None
    rate_limits: Optional[Dict[str, Any]] = None
    features: Optional[Dict[str, bool]] = None
    discovery: Optional[Dict[str, Any]] = None
    plan: Optional[str] = Field(default=None, max_length=32)
    transport: Optional[str] = Field(default=None, max_length=32)
    cli_path: Optional[str] = Field(default=None, max_length=512)
    zdr_only: Optional[bool] = None
    profiles: Optional[Dict[str, Dict[str, Any]]] = None


class ProviderMutationResponse(ResponseSchema):
    status: str = "success"
    provider_id: str
    message: str = ""
    cascade_deleted_models: List[str] = Field(default_factory=list)
    reloaded: bool = False


class ProviderProbeRequest(BaseSchema):
    timeout_seconds: float = Field(default=15.0, ge=1.0, le=120.0)


class ProviderProbeResponse(ResponseSchema):
    status: str = "success"
    provider_id: str
    ok: bool = False
    probe_status: str = "ok"
    fetched_at: Optional[str] = None
    discovered_count: int = 0
    error: Optional[str] = None
    reloaded: bool = False


class TaskRolePatchRequest(BaseSchema):
    primary: Optional[str] = Field(default=None, min_length=1, max_length=160)
    provider: Optional[Union[str, Dict[str, Any]]] = None
    fallback_1: Optional[str] = None
    fallback_2: Optional[str] = None
    fallback_3: Optional[str] = None
    fallbacks: Optional[List[str]] = None
    temperature: Optional[float] = Field(default=None, ge=0.0, le=2.0)
    max_tokens: Optional[int] = Field(default=None, ge=256, le=131072)
    thinking: Optional[Any] = None
    thinking_budget: Optional[int] = Field(default=None, ge=0)
    max_cost_per_call: Optional[float] = Field(default=None, ge=0.0)
    per_model_timeout_seconds: Optional[float] = Field(default=None, ge=1.0)
    reason: Optional[str] = Field(default="Task role updated via Dashboard", max_length=255)


class TaskRoleUpdateResponse(ResponseSchema):
    status: str = "success"
    role: str
    resolved_from: Optional[str] = None
    config: Dict[str, Any] = Field(default_factory=dict)
    tier_models: Dict[str, str] = Field(default_factory=dict)
    reloaded: bool = False
    message: str = ""


class SkillCreateRequest(BaseSchema):
    slug: str = Field(..., min_length=1, max_length=80)
    content: str = Field(..., min_length=1, max_length=64000)
    category: str = Field(default="general", min_length=1, max_length=32)
    description: Optional[str] = Field(default=None, max_length=255)
    tags: Optional[List[str]] = None
    consumers: Optional[List[str]] = None


class SkillUpdateRequest(BaseSchema):
    content: str = Field(..., min_length=1, max_length=64000)
    category: Optional[str] = Field(default=None, min_length=1, max_length=32)
    description: Optional[str] = Field(default=None, max_length=255)
    tags: Optional[List[str]] = None


class SkillDetailResponse(ResponseSchema):
    slug: str
    name: str
    description: str = ""
    category: str = "general"
    tags: List[str] = Field(default_factory=list)
    content: str = ""
    is_protected: bool = False
    is_runtime: bool = False
    consumers: List[str] = Field(default_factory=list)


class SkillConsumersUpdateRequest(BaseSchema):
    agent_roles: List[str] = Field(default_factory=list)


class SkillConsumersResponse(ResponseSchema):
    status: str = "ok"
    slug: str
    consumers: List[str] = Field(default_factory=list)
    count: int = 0


class UiPreferencesPayload(ResponseSchema):
    theme: Literal["light", "dark"] = "light"
    active_tab: str = "chat"
    selected_symbol: Optional[str] = None
    chart_timeframe: Literal["M1", "M5", "M15", "M30", "H1", "H4", "D1", "W1", "MN1"] = "H4"
    indicators: List[str] = Field(default_factory=lambda: ["ema", "smc_bos"])
    updated_at: Optional[str] = None


class UiPreferencesUpdateRequest(BaseSchema):
    theme: Optional[Literal["light", "dark"]] = None
    active_tab: Optional[str] = Field(default=None, min_length=1, max_length=64)
    selected_symbol: Optional[str] = Field(default=None, max_length=32)
    chart_timeframe: Optional[Literal["M1", "M5", "M15", "M30", "H1", "H4", "D1", "W1", "MN1"]] = None
    indicators: Optional[List[str]] = None


class UiPreferencesResponse(ResponseSchema):
    status: str = "success"
    preferences: UiPreferencesPayload
    ws_dispatched: int = 0
