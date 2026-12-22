"""Platform, harness, security, workspace, and MCP Pydantic configuration schemas."""

from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import Field, SecretStr, field_validator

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
        "general": DomainBudgetConfig(
            max_turn_cost_usd=0.75,
            max_wall_clock_seconds=180.0,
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
    preserve_tool_prefix_order: bool | None = True
    per_turn_timeout_seconds: float | None = Field(default=360.0, ge=5.0, le=900.0)
    unified_loop_enabled: bool | None = True
    turnstop_faithfulness_enabled: bool | None = True
    mission_wave_auditor_enabled: bool | None = True
    autonomy_mode: Literal["autonomous_workspace", "supervised", "strict_readonly"] | None = None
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
    default_judge_model: str | None = "openrouter:google/gemini-4-neon"
    default_reference_model: str | None = "openrouter:google/gemini-4-neon"
    default_symbol: str | None = "EURUSD"
    use_fixtures: bool | None = False
    candidates: list[BenchmarkCandidateConfig] | None = Field(default_factory=list)
    tiers: dict[str, BenchmarkTierConfig] | None = Field(default_factory=dict)
    router_matrix: dict[str, list[str]] | None = Field(default_factory=dict)


class SecurityConfig(SubscriptableConfig):
    quarantine_days: int | None = Field(default=30, ge=0, le=365)
    prompt_injection_threshold: float | None = Field(default=0.85, ge=0.0, le=1.0)
    semantic_injection_tier2_enabled: bool | None = True
    ssrf_allowed_ports: list[int] | None = Field(default_factory=lambda: [80, 443])
    denial_breaker_threshold: int | None = Field(default=5, ge=1, le=50)
    audit_logging: bool | None = True
    owner_principal_id: str | None = Field(default="owner", max_length=64)


class HitlConfig(SubscriptableConfig):
    pending_action_ttl_seconds: int = Field(default=300, ge=30, le=900)
    pending_trade_ttl_seconds: int = Field(default=120, ge=30, le=300)
    max_unpresented_age_seconds: int = Field(default=1800, ge=60, le=7200)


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
    polling_enabled: bool | None = True
    voice_transcription_model: str | None = "gemini-3.8-flash"
    voice_native_audio_triage_enabled: bool = False
    media_visual_guard_enabled: bool = True
    connect_timeout: float | None = Field(default=15.0, gt=0.0)
    read_timeout: float | None = Field(default=30.0, gt=0.0)
    write_timeout: float | None = Field(default=20.0, gt=0.0)
    pool_timeout: float | None = Field(default=5.0, gt=0.0)
    get_updates_read_timeout: float | None = Field(default=30.0, gt=0.0)
    proxy_url: str | None = ""
    streaming: bool | None = False
    debounce_window_s: float = Field(default=0.35, ge=0.0, le=10.0)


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
    system_low_ram_mb: float | None = Field(default=512.0, ge=64.0)
    decision_reranker_enabled: bool | None = True
    chronicle_decision_pretriage_enabled: bool | None = True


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
    fail_closed: bool = True


class ConfidenceCalibrationConfig(SubscriptableConfig):
    check_interval_cycles: int = Field(default=10, ge=1)
    min_trades_for_calibration: int = Field(default=20, ge=1)
    decision_model_calibration_enabled: bool = True
    decision_min_samples: int = Field(default=50, ge=1)


class DataQualityConfig(SubscriptableConfig):
    max_brief_age_execution_hours: float | None = Field(default=12.0, gt=0.0)
    max_brief_age_analysis_hours: float | None = Field(default=24.0, gt=0.0)
    brief_validity_hours: float | None = Field(default=12.0, gt=0.0)
    max_stage2_brief_age_hours: float | None = Field(default=12.0, gt=0.0)
    max_ohlcv_age_hours: dict[str, float] | None = None
    max_indicator_age_hours: dict[str, float] | float | None = None
    block_analysis_if_calendar_stale_hours: float | None = Field(default=24.0, gt=0.0)
    max_macro_age_days: dict[str, float] | None = None
    key_data_tolerance: dict[str, float | None] | None = None
    max_news_age_hours: float = Field(default=24.0, gt=0.0)
    require_macro_data: bool = False


class SsvpCdsThresholdsConfig(SubscriptableConfig):
    warning: float = Field(default=0.35, ge=0.0, le=1.0)
    sync_trigger: float = Field(default=0.50, ge=0.0, le=1.0)
    block_buysell: float = Field(default=0.65, ge=0.0, le=1.0)
    abort_all: float = Field(default=0.75, ge=0.0, le=1.0)


class SsvpConfig(SubscriptableConfig):
    enabled: bool = True
    cds_thresholds: SsvpCdsThresholdsConfig | None = None
    max_score_discrepancy_allowed: int = Field(default=3, ge=0, le=20)
    max_score_discrepancy_by_symbol: dict[str, int | float] | None = None
    validate_precomputed_signals: bool = True
    cross_agent_sync_enabled: bool = True
    cross_agent_contradiction_threshold: float = Field(default=0.65, ge=0.0, le=1.0)
    temporal_cds_max_age_spread_hours: float = Field(default=3.0, ge=0.0)
    magnitude_staleness_thresholds: dict[str, float] | None = None
    cot_divergence_thresholds: dict[str, Any] | None = None


class NewsClassificationControlConfig(SubscriptableConfig):
    max_breaking_per_day: int = Field(default=10, ge=0)
    max_targeted_reruns_per_day: int = Field(default=10, ge=0)


class ScrapingSourceConfig(SubscriptableConfig):
    enabled: bool = True
    priority: str = "medium"
    method: str | None = None
    list_url: str | None = None
    channels: list[str] | None = None


class ScrapingConfig(SubscriptableConfig):
    min_interval_minutes: int = Field(default=45, ge=1)
    max_retries: int = Field(default=3, ge=0)
    timeout: int = Field(default=30, ge=1)
    consecutive_failure_alert: int = Field(default=3, ge=1)
    browser_idle_ttl_seconds: int = Field(default=30, ge=5)
    min_browser_free_ram_mb: int = Field(default=350, ge=64)
    browser_tier_mode: Literal["auto", "chrome", "chromium"] = "auto"
    twitter_quarantine_ttl_hours: int = Field(default=6, ge=1)
    tradingview_watchlist_id: str | None = None
    cb_decision_scorer_enabled: bool = True
    sources: dict[str, ScrapingSourceConfig] | None = None


class DataSourcesConfig(SubscriptableConfig):
    fred: dict[str, Any] | None = None
    cftc_cot: dict[str, Any] | None = None
    vix: dict[str, Any] | None = None
    calendar: dict[str, Any] | None = None


class DiscordNotificationConfig(SubscriptableConfig):
    enabled: bool = False
    webhook_url: SecretStr | str | None = ""


class NotificationsConfig(SubscriptableConfig):
    discord: DiscordNotificationConfig | None = None


class DataRetentionDaysConfig(SubscriptableConfig):
    ohlcv_m15: int = Field(default=7, ge=1)
    ohlcv_d1: int = Field(default=400, ge=1)
    ohlcv_h1_h4: int = Field(default=60, ge=1)
    news_items: int = Field(default=30, ge=1)
    activity_log: int = Field(default=90, ge=1)
    asset_analysis: int = Field(default=30, ge=1)
    fundamental_brief: int = Field(default=30, ge=1)
    order_log: int = Field(default=90, ge=1)
    economic_calendar: int = Field(default=30, ge=1)
    vix_data: int = Field(default=60, ge=1)
    risk_state: int = Field(default=90, ge=1)
    technical_indicators: int = Field(default=14, ge=1)
    swing_points: int = Field(default=30, ge=1)
    liquidity_zones: int = Field(default=90, ge=1)
    fvg_zones_filled: int = Field(default=30, ge=1)
    smc_zones: int = Field(default=60, ge=1)
    token_usage_log: int = Field(default=90, ge=1)
    prescreen_log: int = Field(default=30, ge=1)
    news_digest: int = Field(default=30, ge=1)
    trading_events: int = Field(default=90, ge=1)
    cycle_performance: int = Field(default=60, ge=1)
    timesfm_forecasts: int = Field(default=30, ge=1)
    debate_transcripts: int = Field(default=30, ge=1)
    macro_liquidity_credit_metrics: int = Field(default=90, ge=1)
    pattern_screening_cache: int = Field(default=14, ge=1)
    cycle_events: int = Field(default=30, ge=1)
    order_events: int = Field(default=90, ge=1)
    trading_state_logs: int = Field(default=30, ge=1)
    agent_sessions: int = Field(default=90, ge=7)


class WalkForwardConfig(SubscriptableConfig):
    is_window_days: int = Field(default=90, ge=1)
    oos_window_days: int = Field(default=30, ge=1)
    step_days: int = Field(default=30, ge=1)
    purge_days: int = Field(default=2, ge=0)
    embargo_pct: float = Field(default=0.05, ge=0.0, le=0.5)
    n_trials: int = Field(default=20, ge=1)


class BacktestConfig(SubscriptableConfig):
    enforce_risk_gate: bool = True
    default_mode: str = "full"
    step_hours: int = Field(default=6, ge=1)
    initial_equity: float = Field(default=10000.0, gt=0.0)
    latency_ms: float = Field(default=50.0, ge=0.0)
    commission_per_lot_usd: float = Field(default=5.0, ge=0.0)
    max_holding_hours: int = Field(default=72, ge=1)
    use_execution_service: bool = False
    walk_forward: WalkForwardConfig | None = None
    friction_profiles: dict[str, Any] | None = None


class AgenticAnalysisConfig(SubscriptableConfig):
    enabled: bool = True
    max_turns: int = Field(default=30, ge=1)


class DebateEvidenceAuditorConfig(SubscriptableConfig):
    enabled: bool = True
    use_ensemble: bool = True
    reject_threshold: float = Field(default=0.72, ge=0.5, le=1.0)
    low_thinking_threshold: float = Field(default=0.30, ge=0.0, le=0.5)
    jsd_threshold: float = Field(default=0.15, ge=0.0, le=1.0)
    conflict_low_thinking_cap: float = Field(default=0.55, ge=0.0, le=1.0)


class ZomaVisualAuditorConfig(SubscriptableConfig):
    enabled: bool = True
    batch_size: int = Field(default=4, ge=1, le=4)
    flag_threshold: float = Field(default=0.65, ge=0.5, le=1.0)
    advisory_mode: str = "veto"
    down_weight_multiplier: float = Field(default=0.50, ge=0.1, le=1.0)
    llm_outage_fallback_multiplier: float = Field(default=0.50, ge=0.0, le=1.0)
    single_chart_qps_seconds: float = Field(default=1.5, ge=0.0, le=10.0)
    visual_conviction_sizing_mode: Literal["shadow_telemetry", "soft_sizing"] = "shadow_telemetry"
    visual_conviction_auto_promote_approved: bool = False
    image_resolution: Literal["low", "medium", "high"] = "medium"
    max_calls_per_minute: float | None = Field(default=None, ge=1.0, le=1000.0)


class AnalysisConfig(SubscriptableConfig):
    stage2_max_bundle_chars: int = Field(default=14000, ge=1000)
    stage2_recovery_max_tool_turns: int = Field(default=8, ge=1)
    fundamental_model_escalation: str | None = None
    fundamental_escalation_threshold: float = Field(default=0.6, ge=0.0, le=1.0)
    fundamental_max_retries: int = Field(default=3, ge=0)
    fundamental_retry_base_delay: int = Field(default=5, ge=0)
    stage2_max_tool_turns: int = Field(default=25, ge=1)
    stage2_max_tool_turns_fallback: int = Field(default=30, ge=1)
    enable_fallback_brief: bool = True
    enable_preflight_gate: bool = True
    decision_failure_taxonomy_enabled: bool = True
    portfolio_crowding_pretriage_enabled: bool = True
    agentic: AgenticAnalysisConfig | None = None
    debate_evidence_auditor: DebateEvidenceAuditorConfig | None = None
    zoma_visual_auditor: ZomaVisualAuditorConfig | None = None
    cognitive_auditor: dict[str, Any] | None = None


class AgentArchitectureConfig(SubscriptableConfig):
    specialist_decomposition: bool = True
    enable_debate: bool = True
    debate_rounds: int = Field(default=2, ge=1)
    paper_whatifs: bool = True
    deterministic_risk_gate: bool = True


class SearchConfig(SubscriptableConfig):
    tavily_api_keys: SecretStr | str | None = ""
    tavily_api_key: SecretStr | str | None = ""
    brave_api_key: SecretStr | str | None = ""
    default_provider: str = "tavily"
    cache_ttl_minutes: int = Field(default=15, ge=0)
    max_results_per_query: int = Field(default=5, ge=1, le=50)
    max_cache_size: int = Field(default=500, ge=1)


class PatternSimilarityConfig(SubscriptableConfig):
    enabled: bool = True
    inject_to_prefetch: bool = True
    top_k: int = Field(default=5, ge=1)
    min_similarity: float = Field(default=0.75, ge=0.0, le=1.0)
    min_matches_for_signal: int = Field(default=3, ge=1)
    cross_symbol_enabled: bool = True
    cross_symbol_weight: float = Field(default=0.5, ge=0.0, le=1.0)
    cross_symbol_max_symbols: int = Field(default=3, ge=1)
    llm_context_verify: bool = True
    web_search_fallback: bool = False
    window_sizes: dict[str, int] | None = None
    lookback_years: dict[str, float] | None = None


class ScenarioTreeConfig(SubscriptableConfig):
    enabled: bool = True
    ev_threshold: float = Field(default=0.25)
    min_dominant_prob: float = Field(default=0.55, ge=0.0, le=1.0)


class ContextCompactionConfig(SubscriptableConfig):
    enabled: bool = True
    spill_threshold_tokens: int = Field(default=4000, ge=256)
    tool_condense_threshold_tokens: int = Field(default=2000, ge=256)
    salience_scorer_enabled: bool = True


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
    startup_delay_seconds: float = Field(default=60.0, ge=0.0)
    lookback_days: int = Field(default=120, ge=1)
    is_window_days: int = Field(default=60, ge=1)
    oos_window_days: int = Field(default=20, ge=1)
    step_days: int = Field(default=20, ge=1)
    min_wfe: float = Field(default=0.6)
    min_oos_sharpe: float = Field(default=0.5)
    max_drawdown_limit: float = Field(default=20.0, gt=0.0, le=100.0)


class StrategySynthesisConfig(SubscriptableConfig):
    enabled: bool = False
    interval_hours: float = Field(default=48.0, gt=0.0)
    startup_delay_seconds: float = Field(default=90.0, ge=0.0)
    min_sharpe: float = Field(default=1.5)
    max_drawdown_pct: float = Field(default=10.0, gt=0.0)
    min_trades: int = Field(default=5, ge=1)
    walk_forward_enabled: bool = True
    min_walk_forward_sharpe: float = Field(default=1.0)
    min_walk_forward_efficiency: float = Field(default=0.4)
    target_symbols: list[str] | None = None
    concepts: list[str] | None = None


class NewsSliceScheduleConfig(SubscriptableConfig):
    interval_minutes: int = Field(default=120, ge=1)


class NewsClassificationConfig(SubscriptableConfig):
    slice_schedule: NewsSliceScheduleConfig | None = None
    batch_size: int | None = Field(default=None, ge=1)
    batch_timeout_seconds: float = Field(default=45.0, gt=0.0)
    max_classify_items: int = Field(default=400, ge=1)
    max_pass_seconds: float = Field(default=120.0, gt=0.0)
    watcher_timeout_seconds: float = Field(default=150.0, gt=0.0)
    decision_max_concurrency: int = Field(default=4, ge=1, le=10)
    decision_pacing_seconds: float = Field(default=0.75, ge=0.0, le=10.0)
    decision_multi_item_batch: bool = Field(default=True)
    decision_multi_item_chunk_size: int = Field(default=12, ge=1, le=20)
    urgent_tail_threshold: float = Field(default=0.20, ge=0.05, le=0.50)
    digest_decision_gate_enabled: bool = Field(default=True)


class CronConfig(SubscriptableConfig):
    allow_shell_execution: bool = False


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


class UIConfig(SubscriptableConfig):
    theme: str | None = Field(default="retro_vintage")


_SAFE_UI_TOKEN_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")


class UiPreferencesConfig(SubscriptableConfig):
    """Typed persistent dashboard UI preferences (isolated from CLI TUI theme config)."""

    theme: Literal["light", "dark"] = Field(default="light")
    active_tab: str = Field(default="chat", min_length=1, max_length=64)
    selected_symbol: str | None = Field(default=None, max_length=32)
    chart_timeframe: Literal["M1", "M5", "M15", "M30", "H1", "H4", "D1", "W1", "MN1"] = Field(default="H4")
    indicators: list[str] = Field(default_factory=lambda: ["ema", "smc_bos"])
    updated_at: str | None = Field(default=None, max_length=64)

    @field_validator("active_tab")
    @classmethod
    def _validate_active_tab(cls, value: str) -> str:
        clean = value.strip()
        if not _SAFE_UI_TOKEN_RE.fullmatch(clean):
            raise ValueError(f"Unsafe active_tab identifier: {value!r}")
        return clean

    @field_validator("selected_symbol")
    @classmethod
    def _validate_symbol(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        clean = value.strip().upper()
        if not re.fullmatch(r"^[A-Z0-9._-]{1,32}$", clean):
            raise ValueError(f"Invalid symbol token for ui_preferences: {value!r}")
        return clean

    @field_validator("indicators")
    @classmethod
    def _validate_indicators(cls, value: list[str]) -> list[str]:
        cleaned: list[str] = []
        for item in value:
            tok = str(item).strip().lower()
            if not _SAFE_UI_TOKEN_RE.fullmatch(tok):
                raise ValueError(f"Invalid indicator token: {item!r}")
            if tok not in cleaned:
                cleaned.append(tok)
        return cleaned
