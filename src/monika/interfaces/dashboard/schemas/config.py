# ==============================================================================
# File: interfaces/dashboard/schemas/config.py
# Description: Configuration, Strategy Profiles, Plugins, Skills & Harness Schemas
# ==============================================================================

from __future__ import annotations

from typing import Any, Dict, List, Optional, Union

from pydantic import Field

from monika.interfaces.dashboard.schemas.system import BaseSchema


class ConfigSettingsResponse(BaseSchema):
    status: str = "success"
    settings: Dict[str, Any] = Field(default_factory=dict)
    raw_yaml: Optional[str] = None
    file_path: Optional[str] = None
    active_profile: Optional[str] = None
    updated_at: Optional[str] = None


class ConfigUpdateResponse(BaseSchema):
    status: str = "success"
    message: str = "Configuration updated successfully"
    updated_keys: List[str] = Field(default_factory=list)
    backup_path: Optional[str] = None
    timestamped_backup: Optional[str] = None
    reloaded: Optional[bool] = None
    paper_trading_enabled: Optional[bool] = None


class StrategyProfileSpec(BaseSchema):
    profile_id: str
    label: str
    short_name: str
    description: str
    decision_mode: str
    ai_engine: str = "classic_confluence"
    expected_trades_per_year: str
    expected_win_rate_pct: str
    expected_cagr_pct: str
    expected_max_dd_pct: str
    risk: Dict[str, Any] = Field(default_factory=dict)
    asset_universe: List[str] = Field(default_factory=list)
    strategies: Dict[str, Any] = Field(default_factory=dict)
    aliases: List[str] = Field(default_factory=list)
    auto_execute_min_confluence: Optional[float] = None


class StrategyProfilesResponse(BaseSchema):
    status: str = "success"
    active_profile: str
    decision_mode: str
    ai_engine: str = "classic_confluence"
    paper_trading_enabled: bool = True
    risk_percent_per_trade: float = 1.25
    max_risk_amount_usd: Optional[float] = None
    max_portfolio_heat_pct: float = 20.0
    strategies: Dict[str, Any] = Field(default_factory=dict)
    profiles: List[StrategyProfileSpec] = Field(default_factory=list)


class StrategyProfileSelectResponse(BaseSchema):
    status: str = "success"
    strategy_profile: str
    decision_mode: str
    ai_engine: str = "classic_confluence"
    paper_trading_enabled: bool = True
    reloaded: bool = False
    message: str = ""


class StrategyToggleResponse(BaseSchema):
    status: str = "success"
    strategy_id: str
    enabled: bool
    reloaded: bool = False
    message: str = ""


class PluginItem(BaseSchema):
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


class PluginsResponse(BaseSchema):
    status: str = "ok"
    count: int = 0
    total: int = 0
    plugins: List[PluginItem] = Field(default_factory=list)


class PluginCatalogItem(BaseSchema):
    id: str
    name: str
    package: str
    category: str
    version: str
    author: str
    description: str
    default_enabled: bool = False


class PluginCatalogResponse(BaseSchema):
    status: str = "ok"
    count: int = 0
    catalog: List[PluginCatalogItem] = Field(default_factory=list)


class PluginToggleResponse(BaseSchema):
    status: str
    message: str = ""
    plugin_id: Optional[str] = None
    enabled: Optional[bool] = None
    plugins: List[PluginItem] = Field(default_factory=list)


class PluginInstallResponse(BaseSchema):
    status: str
    package_name: str
    output: str = ""
    plugins: List[PluginItem] = Field(default_factory=list)


class SkillCatalogItem(BaseSchema):
    name: str
    description: str = ""
    markets: List[str] = Field(default_factory=list)
    requires_tools: List[str] = Field(default_factory=list)
    fallback_for_tools: List[str] = Field(default_factory=list)
    is_playbook: bool = False


class SkillsCatalogResponse(BaseSchema):
    skills: List[SkillCatalogItem] = Field(default_factory=list)
    total: int = 0


class CrystallizedSkillItem(BaseSchema):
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


class CrystallizedSkillsResponse(BaseSchema):
    skills: List[CrystallizedSkillItem] = Field(default_factory=list)
    total: int = 0


class SkillStatsResponse(BaseSchema):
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


class SkillActionResponse(BaseSchema):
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


class QuantTearsheetResponse(BaseSchema):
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


class HarnessTreeResponse(BaseSchema):
    status: str = "healthy"
    surface_name: str
    total_components: int = 0
    always_on_chars: int = 0
    always_on_max_chars: int = 0
    components: List[Dict[str, Any]] = Field(default_factory=list)


class HarnessLibraryResponse(BaseSchema):
    total_domains: int = 0
    domains: List[Dict[str, Any]] = Field(default_factory=list)


class HarnessCycleResponse(BaseSchema):
    run_id: str
    domain: str
    chosen_candidate: str
    chosen_is_base: bool = False
    composite_score: float = 0.0
    why: str = ""
    was_modified: bool = False
    experience_recorded: bool = False
    summary: Optional[Any] = None
