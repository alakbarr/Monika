"""Platform, harness, security, workspace, and MCP Pydantic configuration schemas."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import Field, SecretStr, model_validator

from monika.core.config._schemas_trading import SubscriptableConfig


class DomainBudgetConfig(SubscriptableConfig):
    max_turn_cost_usd: float | None = Field(default=None, ge=0.0)
    max_wall_clock_seconds: float | None = Field(default=None, ge=0.0)
    max_data_age_seconds: float | None = Field(default=None, ge=0.0)
    require_quantitative_grounding: bool = False
    require_deliverable_files: bool = False


def _default_domain_budgets() -> dict[str, DomainBudgetConfig]:
    return {
        "trading": DomainBudgetConfig(
            max_turn_cost_usd=1.50,
            max_wall_clock_seconds=180.0,
            max_data_age_seconds=15.0,
            require_quantitative_grounding=True,
            require_deliverable_files=False,
        ),
        "coding": DomainBudgetConfig(
            max_turn_cost_usd=3.50,
            max_wall_clock_seconds=600.0,
            max_data_age_seconds=None,
            require_quantitative_grounding=False,
            require_deliverable_files=True,
        ),
        "research": DomainBudgetConfig(
            max_turn_cost_usd=2.00,
            max_wall_clock_seconds=300.0,
            max_data_age_seconds=None,
            require_quantitative_grounding=False,
            require_deliverable_files=False,
        ),
        "cua": DomainBudgetConfig(
            max_turn_cost_usd=2.00,
            max_wall_clock_seconds=300.0,
            max_data_age_seconds=None,
            require_quantitative_grounding=False,
            require_deliverable_files=False,
        ),
        "chat": DomainBudgetConfig(
            max_turn_cost_usd=1.00,
            max_wall_clock_seconds=120.0,
            max_data_age_seconds=None,
            require_quantitative_grounding=False,
            require_deliverable_files=False,
        ),
        "subagent": DomainBudgetConfig(
            max_turn_cost_usd=1.00,
            max_wall_clock_seconds=180.0,
            max_data_age_seconds=None,
            require_quantitative_grounding=False,
            require_deliverable_files=False,
        ),
    }


class HarnessConfig(SubscriptableConfig):
    compaction_cooldown_seconds: float | None = Field(default=120.0, ge=0.0)
    max_context_chars: int | None = Field(default=100000, ge=1000)
    retain_recent_turns: int | None = Field(default=2, ge=1)
    preserve_tool_prefix: bool | None = True
    domain_budgets: dict[str, DomainBudgetConfig] = Field(default_factory=_default_domain_budgets)


class EvalsConfig(SubscriptableConfig):
    simulation_clock_enabled: bool | None = True


class BenchmarkCandidateConfig(SubscriptableConfig):
    id: str
    name: str
    provider: str
    model_id: str
    input_cost_per_m: float | None = 0.0
    output_cost_per_m: float | None = 0.0
    latency_sla_ms: float | None = None
    tier: str | None = "cheap_smart"
    enabled: bool | None = True
    tags: list[str] | None = Field(default_factory=list)


class BenchmarkTierConfig(SubscriptableConfig):
    name: str
    description: str | None = ""
    target_tasks: list[str] | None = Field(default_factory=list)
    models: list[str] | None = Field(default_factory=list)


class BenchmarkConfig(SubscriptableConfig):
    max_drift_pct: float | None = Field(default=15.0, ge=0.0)
    default_judge_model: str | None = "anthropic:claude-3-5-sonnet-20241022"
    default_reference_model: str | None = "anthropic:claude-3-5-sonnet-20241022"
    default_symbol: str | None = "EURUSD"
    use_fixtures: bool | None = False
    candidates: list[BenchmarkCandidateConfig] | None = Field(default_factory=list)
    tiers: dict[str, BenchmarkTierConfig] | None = Field(default_factory=dict)
    router_matrix: dict[str, list[str]] | None = Field(default_factory=dict)


class SecurityConfig(SubscriptableConfig):
    quarantine_days: int | None = Field(default=30, ge=0, le=365)
    prompt_injection_threshold: float | None = Field(default=0.85, ge=0.0, le=1.0)
    ssrf_allowed_ports: list[int] | None = Field(default_factory=lambda: [80, 443])
    denial_breaker_threshold: int | None = Field(default=5, ge=1, le=50)
    audit_logging: bool | None = True


class DatabaseBackupConfig(SubscriptableConfig):
    enabled: bool = True
    backup_dir: str = "backups"
    keep_last_n: int = Field(default=7, ge=1)


class DatabaseConfig(SubscriptableConfig):
    url: SecretStr | None = None
    echo: bool | None = False
    pool_size: int | None = Field(default=5, ge=1, le=100)
    max_overflow: int | None = Field(default=10, ge=0, le=100)
    backup: DatabaseBackupConfig | None = None


class TelegramConfig(SubscriptableConfig):
    bot_token: SecretStr | None = None
    chat_id: str | None = None
    enabled: bool | None = False
    voice_transcription_model: str | None = "gemini-3.8-flash"
    connect_timeout: float | None = Field(default=15.0, gt=0.0)
    read_timeout: float | None = Field(default=30.0, gt=0.0)
    write_timeout: float | None = Field(default=20.0, gt=0.0)
    pool_timeout: float | None = Field(default=5.0, gt=0.0)
    get_updates_read_timeout: float | None = Field(default=30.0, gt=0.0)
    proxy_url: str | None = ""


class GuardianConfig(SubscriptableConfig):
    heartbeat_stale_threshold_seconds: float | None = Field(default=240.0, ge=30.0, le=1800.0)
    port: int | None = Field(default=8001, ge=1024, le=65535)


class MemorySupervisorConfig(SubscriptableConfig):
    enabled: bool | None = True
    interval_seconds: float | None = Field(default=30.0, ge=1.0)
    warn_mb: float | None = Field(default=2400.0, ge=50.0)
    compact_mb: float | None = Field(default=2800.0, ge=100.0)
    hard_limit_mb: float | None = Field(default=3400.0, ge=200.0)
    cooldown_seconds: float | None = Field(default=300.0, ge=10.0)


class OtlpConfig(SubscriptableConfig):
    enabled: bool | None = False
    endpoint: str | None = "http://localhost:4318/v1/traces"
    batch_size: int | None = Field(default=50, ge=1, le=5000)
    flush_interval_s: float | None = Field(default=10.0, ge=0.5, le=300.0)


class ObservabilityConfig(SubscriptableConfig):
    otlp: OtlpConfig | None = Field(default_factory=OtlpConfig)


class LearningConfig(SubscriptableConfig):
    min_crystallization_wins: int = Field(default=5, ge=1)


class AdversarialCheckConfig(SubscriptableConfig):
    enabled: bool = True
    alert_on_extreme_only: bool = False
    hard_block_on_rr_error: bool = True
    hard_block_on_direction_conflict: bool = True


class ConfidenceCalibrationConfig(SubscriptableConfig):
    check_interval_cycles: int = Field(default=10, ge=1)
    min_trades_for_calibration: int = Field(default=20, ge=1)


class DataQualityConfig(SubscriptableConfig):
    max_brief_age_execution_hours: float | None = Field(default=12.0, gt=0.0)
    max_brief_age_analysis_hours: float | None = Field(default=24.0, gt=0.0)
    brief_validity_hours: float | None = Field(default=12.0, gt=0.0)
    max_stage2_brief_age_hours: float | None = Field(default=12.0, gt=0.0)
    max_ohlcv_age_hours: dict[str, float] | None = None
    max_indicator_age_hours: dict[str, float] | None = None
    block_analysis_if_calendar_stale_hours: float | None = Field(default=24.0, gt=0.0)
    max_macro_age_days: dict[str, float] | None = None
    key_data_tolerance: dict[str, float | None] | None = None


class SsvpCdsThresholdsConfig(SubscriptableConfig):
    warning: float = Field(default=0.25, ge=0.0, le=1.0)
    sync_trigger: float = Field(default=0.35, ge=0.0, le=1.0)
    block_buysell: float = Field(default=0.50, ge=0.0, le=1.0)
    abort_all: float = Field(default=0.70, ge=0.0, le=1.0)


class SsvpConfig(SubscriptableConfig):
    enabled: bool = True
    cds_thresholds: SsvpCdsThresholdsConfig | None = None
    max_score_discrepancy_allowed: int = Field(default=3, ge=0, le=20)
    max_score_discrepancy_by_symbol: dict[str, int | float] | None = None
    require_adjudication_in_rationale: bool = True
    validate_precomputed_signals: bool = True
    precomputed_signal_confidence_threshold: float = Field(default=0.5, ge=0.0, le=1.0)
    cross_agent_sync_enabled: bool = True
    cross_agent_contradiction_threshold: float = Field(default=0.4, ge=0.0, le=1.0)
    temporal_cds_max_age_spread_hours: float = Field(default=6.0, ge=0.0)
    magnitude_staleness_thresholds: dict[str, float] | None = None
    require_substantive_adjudication: bool = True
    adjudication_min_explanation_chars: int = Field(default=20, ge=0)
    post_event_brief_staleness_check: bool = True
    post_event_surprise_threshold_pct: int = Field(default=10, ge=0)
    post_event_lookback_hours: int = Field(default=4, ge=0)
    cds_calibration_enabled: bool = True
    cds_calibration_interval_hours: int = Field(default=24, ge=1)
    cds_calibration_min_trades: int = Field(default=10, ge=1)
    cds_predictive_threshold_gap: float = Field(default=0.1, ge=0.0)
    specialist_conflict_detection: bool = True
    specialist_conflict_requires_adjudication: bool = True
    context_split_detection: bool = True
    context_split_alert_on_actionable: bool = True


class NewsClassificationControlConfig(SubscriptableConfig):
    max_breaking_per_day: int = Field(default=5, ge=0)
    max_targeted_reruns_per_day: int = Field(default=10, ge=0)


class ScrapingSourceConfig(SubscriptableConfig):
    enabled: bool = True
    priority: str = "medium"
    method: str | None = None


class ScrapingConfig(SubscriptableConfig):
    min_interval_minutes: int = Field(default=5, ge=1)
    rate_limit_seconds: int = Field(default=2, ge=0)
    max_retries: int = Field(default=3, ge=0)
    timeout: int = Field(default=30, ge=1)
    consecutive_failure_alert: int = Field(default=3, ge=1)
    browser_idle_ttl_seconds: int = Field(default=30, ge=5)
    min_browser_free_ram_mb: int = Field(default=350, ge=64)
    browser_tier_mode: Literal["auto", "chrome", "chromium"] = "auto"
    twitter_quarantine_ttl_hours: int = Field(default=6, ge=1)
    sources: dict[str, ScrapingSourceConfig] | None = None
    finnhub_calendar_fallback: dict[str, Any] | None = None


class DataSourcesConfig(SubscriptableConfig):
    fred: dict[str, Any] | None = None
    cftc_cot: dict[str, Any] | None = None
    vix: dict[str, Any] | None = None


class DiscordNotificationConfig(SubscriptableConfig):
    enabled: bool = False
    webhook_url: SecretStr | str | None = ""


class NotificationsConfig(SubscriptableConfig):
    discord: DiscordNotificationConfig | None = None


class ClaudeConfig(SubscriptableConfig):
    fundamental_model_escalation: str | None = "claude-opus-5"
    fundamental_escalation_threshold: float = Field(default=0.6, ge=0.0, le=1.0)
    fundamental_max_retries: int = Field(default=3, ge=0)
    fundamental_retry_base_delay: int = Field(default=2, ge=0)
    stage2_max_tool_turns: int = Field(default=15, ge=1)
    stage2_max_tool_turns_fallback: int = Field(default=10, ge=1)


class DataRetentionDaysConfig(SubscriptableConfig):
    ohlcv_m15: int = Field(default=90, ge=1)
    ohlcv_d1: int = Field(default=1825, ge=1)
    ohlcv_h1_h4: int = Field(default=365, ge=1)
    news_items: int = Field(default=90, ge=1)
    activity_log: int = Field(default=60, ge=1)
    asset_analysis: int = Field(default=180, ge=1)
    fundamental_brief: int = Field(default=180, ge=1)
    order_log: int = Field(default=365, ge=1)
    economic_calendar: int = Field(default=180, ge=1)
    vix_data: int = Field(default=1825, ge=1)
    risk_state: int = Field(default=180, ge=1)
    technical_indicators: int = Field(default=180, ge=1)
    swing_points: int = Field(default=365, ge=1)
    liquidity_zones: int = Field(default=365, ge=1)
    fvg_zones_filled: int = Field(default=90, ge=1)


class WalkForwardConfig(SubscriptableConfig):
    is_window_days: int = Field(default=180, ge=1)
    oos_window_days: int = Field(default=60, ge=1)
    step_days: int = Field(default=30, ge=1)
    purge_days: int = Field(default=2, ge=0)
    embargo_pct: float = Field(default=0.05, ge=0.0, le=0.5)
    n_trials: int = Field(default=10, ge=1)


class BacktestConfig(SubscriptableConfig):
    enforce_risk_gate: bool = True
    default_mode: str = "deterministic"
    step_hours: int = Field(default=4, ge=1)
    initial_equity: float = Field(default=10000.0, gt=0.0)
    min_bars_between_signals: int = Field(default=3, ge=0)
    latency_ms: float = Field(default=50.0, ge=0.0)
    commission_per_lot_usd: float = Field(default=7.0, ge=0.0)
    max_holding_hours: int = Field(default=48, ge=1)
    walk_forward: WalkForwardConfig | None = None
    friction_profiles: dict[str, Any] | None = None


class AgenticAnalysisConfig(SubscriptableConfig):
    enabled: bool = True
    max_turns: int = Field(default=6, ge=1)
    allow_web_search_escalation: bool = True


class AnalysisConfig(SubscriptableConfig):
    stage2_max_bundle_chars: int = Field(default=120000, ge=1000)
    stage2_recovery_max_tool_turns: int = Field(default=4, ge=1)
    agentic: AgenticAnalysisConfig | None = None


class AgentArchitectureConfig(SubscriptableConfig):
    specialist_decomposition: bool = True
    enable_debate: bool = True
    debate_rounds: int = Field(default=2, ge=1)
    risk_debate_rounds: int = Field(default=1, ge=1)
    memory_reflection: bool = True
    paper_whatifs: bool = True
    deterministic_risk_gate: bool = True


class SearchConfig(SubscriptableConfig):
    tavily_api_keys: SecretStr | str | None = ""
    tavily_api_key: SecretStr | str | None = ""
    brave_api_key: SecretStr | str | None = ""
    default_provider: str = "tavily"
    cache_ttl_minutes: int = Field(default=30, ge=0)
    max_results_per_query: int = Field(default=5, ge=1, le=50)


class PatternAutoBootstrapConfig(SubscriptableConfig):
    seed_macro_milestones: bool = True
    yfinance_backfill_years: int = Field(default=10, ge=1)
    ohlcv_fallback_enabled: bool = True


class PatternSimilarityConfig(SubscriptableConfig):
    enabled: bool = True
    inject_to_prefetch: bool = True
    top_k: int = Field(default=5, ge=1)
    min_similarity: float = Field(default=0.75, ge=0.0, le=1.0)
    min_matches_for_signal: int = Field(default=3, ge=1)
    significance_level: float = Field(default=0.05, gt=0.0, le=1.0)
    cross_symbol_enabled: bool = True
    cross_symbol_weight: float = Field(default=0.5, ge=0.0, le=1.0)
    cross_symbol_max_symbols: int = Field(default=3, ge=1)
    llm_context_verify: bool = True
    web_search_fallback: bool = False
    window_sizes: dict[str, int] | None = None
    lookback_years: dict[str, float] | None = None
    auto_bootstrap: PatternAutoBootstrapConfig | None = None


class ScenarioTreeConfig(SubscriptableConfig):
    enabled: bool = True
    ev_threshold: float = Field(default=0.25)
    min_dominant_prob: float = Field(default=0.55, ge=0.0, le=1.0)
    branch_types: list[str] = Field(default_factory=list)
    persist_trees: bool = True


class ContextCompactionConfig(SubscriptableConfig):
    enabled: bool = True
    synthesis_threshold: float = Field(default=0.75, ge=0.0, le=1.0)
    emergency_threshold: float = Field(default=0.90, ge=0.0, le=1.0)


class ProgressiveToolsConfig(SubscriptableConfig):
    enabled: bool = True
    core_primitives_only: bool = False
    enable_category_loading: bool = True


class GepaEvolutionConfig(SubscriptableConfig):
    enabled: bool = True
    schedule_interval_days: int = Field(default=7, ge=1)
    trade_count_threshold: int = Field(default=25, ge=1)
    drawdown_breaker_pct: float = Field(default=5.0, gt=0.0)
    min_cooldown_days: int = Field(default=3, ge=0)


class VerificationEngineConfig(SubscriptableConfig):
    enabled: bool = True
    strict_pre_trade_assertions: bool = True
    post_execution_reconciliation: bool = True


class AlphaDiscoveryConfig(SubscriptableConfig):
    enabled: bool = True
    interval_hours: float = Field(default=24.0, gt=0.0)
    lookback_days: int = Field(default=365, ge=1)
    is_window_days: int = Field(default=180, ge=1)
    oos_window_days: int = Field(default=60, ge=1)
    step_days: int = Field(default=30, ge=1)
    min_wfe: float = Field(default=0.5)
    min_oos_sharpe: float = Field(default=0.5)
    max_drawdown_limit: float = Field(default=0.15, gt=0.0)


class StrategySynthesisConfig(SubscriptableConfig):
    enabled: bool = False
    interval_hours: float = Field(default=24.0, gt=0.0)
    min_sharpe: float = Field(default=1.0)
    max_drawdown_pct: float = Field(default=15.0, gt=0.0)
    min_trades: int = Field(default=30, ge=1)
    walk_forward_enabled: bool = True
    min_walk_forward_sharpe: float = Field(default=0.5)
    min_walk_forward_efficiency: float = Field(default=0.5)


class NewsSliceScheduleConfig(SubscriptableConfig):
    interval_minutes: int = Field(default=15, ge=1)


class NewsClassificationConfig(SubscriptableConfig):
    slice_schedule: NewsSliceScheduleConfig | None = None


class ObsidianWorkspaceConfig(SubscriptableConfig):
    enabled: bool = False
    vault_path: str = ""
    journal_folder: str = "Trading Journal"


class ExcelWorkspaceConfig(SubscriptableConfig):
    enabled: bool = False
    journal_path: str = ""
    sheet_name: str = "Trades"


class GoogleWorkspaceConfig(SubscriptableConfig):
    enabled: bool = False
    folder_id: str = ""
    user_email: str = ""


class WorkspaceConfig(SubscriptableConfig):
    obsidian: ObsidianWorkspaceConfig | None = None
    excel: ExcelWorkspaceConfig | None = None
    google: GoogleWorkspaceConfig | None = None


class McpServerConfig(SubscriptableConfig):
    enabled: bool = False
    transport: str = "stdio"
    command: str = ""
    args: list[str] = Field(default_factory=list)
    env: dict[str, str] | None = None
    url: str | None = None
    allow_local_mcp: bool = False
    auth_token: SecretStr | None = None
    proxy: str | None = None
    timeout_seconds: float | None = Field(default=None, gt=0.0)
    description: str = ""


class McpClientConfig(SubscriptableConfig):
    timeout_seconds: int = Field(default=30, ge=1)
    servers: dict[str, McpServerConfig] | None = Field(default_factory=dict)


class McpConfig(SubscriptableConfig):
    enabled: bool = False
    client: McpClientConfig | None = None
