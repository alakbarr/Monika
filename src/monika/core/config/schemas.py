"""
Pydantic Schemas for strongly-typed configuration validation (H6, M-3, M-4, Wave 5 strict extra='forbid').
"""

from __future__ import annotations

from typing import Any, Literal as Literal, Union as Union

from pydantic import BaseModel as BaseModel, ConfigDict, Field, SecretStr as SecretStr, model_validator

from monika.core.config._schemas_orchestration import (
    AutonomousOrchestratorConfig as AutonomousOrchestratorConfig,
)
from monika.core.config._schemas_platform import (
    DomainBudgetConfig as DomainBudgetConfig,
    _default_domain_budgets as _default_domain_budgets,
    HarnessConfig as HarnessConfig,
    EvalsConfig as EvalsConfig,
    BenchmarkCandidateConfig as BenchmarkCandidateConfig,
    BenchmarkTierConfig as BenchmarkTierConfig,
    BenchmarkConfig as BenchmarkConfig,
    SecurityConfig as SecurityConfig,
    HitlConfig as HitlConfig,
    DatabaseBackupConfig as DatabaseBackupConfig,
    DatabaseConfig as DatabaseConfig,
    TelegramConfig as TelegramConfig,
    GuardianConfig as GuardianConfig,
    MemorySupervisorConfig as MemorySupervisorConfig,
    OtlpConfig as OtlpConfig,
    ObservabilityConfig as ObservabilityConfig,
    LearningConfig as LearningConfig,
    AdversarialCheckConfig as AdversarialCheckConfig,
    ConfidenceCalibrationConfig as ConfidenceCalibrationConfig,
    DataQualityConfig as DataQualityConfig,
    SsvpCdsThresholdsConfig as SsvpCdsThresholdsConfig,
    SsvpConfig as SsvpConfig,
    NewsClassificationControlConfig as NewsClassificationControlConfig,
    ScrapingSourceConfig as ScrapingSourceConfig,
    ScrapingConfig as ScrapingConfig,
    DataSourcesConfig as DataSourcesConfig,
    DiscordNotificationConfig as DiscordNotificationConfig,
    NotificationsConfig as NotificationsConfig,
    DataRetentionDaysConfig as DataRetentionDaysConfig,
    WalkForwardConfig as WalkForwardConfig,
    BacktestConfig as BacktestConfig,
    AgenticAnalysisConfig as AgenticAnalysisConfig,
    DebateEvidenceAuditorConfig as DebateEvidenceAuditorConfig,
    ZomaVisualAuditorConfig as ZomaVisualAuditorConfig,
    AnalysisConfig as AnalysisConfig,
    AgentArchitectureConfig as AgentArchitectureConfig,
    SearchConfig as SearchConfig,
    PatternSimilarityConfig as PatternSimilarityConfig,
    ScenarioTreeConfig as ScenarioTreeConfig,
    ContextCompactionConfig as ContextCompactionConfig,
    GepaEvolutionConfig as GepaEvolutionConfig,
    VerificationEngineConfig as VerificationEngineConfig,
    AlphaDiscoveryConfig as AlphaDiscoveryConfig,
    StrategySynthesisConfig as StrategySynthesisConfig,
    NewsSliceScheduleConfig as NewsSliceScheduleConfig,
    NewsClassificationConfig as NewsClassificationConfig,
    CronConfig as CronConfig,
    ObsidianWorkspaceConfig as ObsidianWorkspaceConfig,
    ExcelWorkspaceConfig as ExcelWorkspaceConfig,
    GoogleWorkspaceConfig as GoogleWorkspaceConfig,
    WorkspaceConfig as WorkspaceConfig,
    McpServerConfig as McpServerConfig,
    McpClientConfig as McpClientConfig,
    McpConfig as McpConfig,
    UIConfig as UIConfig,
    UiPreferencesConfig as UiPreferencesConfig,
)
from monika.core.config._schemas_trading import (
    SubscriptableConfig as SubscriptableConfig,
    VixThresholdsConfig as VixThresholdsConfig,
    FlashCrashSymbolRuleConfig as FlashCrashSymbolRuleConfig,
    FlashCrashConfig as FlashCrashConfig,
    VolatilityParityConfig as VolatilityParityConfig,
    RiskConfig as RiskConfig,
    PaperTradingConfig as PaperTradingConfig,
    TaskRoleConfig as TaskRoleConfig,
    DiscoverySettingsConfig as DiscoverySettingsConfig,
    SmallRolesAnchorConfig as SmallRolesAnchorConfig,
    CacheWarmingConfig as CacheWarmingConfig,
    CycleBudgetConfig as CycleBudgetConfig,
    DecisionEnsembleConfig as DecisionEnsembleConfig,
    CostBucketConfig as CostBucketConfig,
    CostTrackingConfig as CostTrackingConfig,
    LLMConfig as LLMConfig,
    SchedulerConfig as SchedulerConfig,
    IBKRConfig as IBKRConfig,
    ExecutionConfig as ExecutionConfig,
    IndicatorsConfig as IndicatorsConfig,
    PositionReviewConfig as PositionReviewConfig,
    PositionGuardianConfig as PositionGuardianConfig,
    WeekendManagementConfig as WeekendManagementConfig,
    SignalArbitrationConfig as SignalArbitrationConfig,
    EdgeStatsTrackerConfig as EdgeStatsTrackerConfig,
    EdgeTrendTrailingConfig as EdgeTrendTrailingConfig,
    EdgeGapFadeConfig as EdgeGapFadeConfig,
    EdgeTsmMomentumConfig as EdgeTsmMomentumConfig,
    EdgeXauTrendEngineConfig as EdgeXauTrendEngineConfig,
    EdgeBtcDonchianBreakoutConfig as EdgeBtcDonchianBreakoutConfig,
    EdgeXtiPairsReadinessConfig as EdgeXtiPairsReadinessConfig,
    EdgeLiquiditySweepConfig as EdgeLiquiditySweepConfig,
    EdgeMacroBiasConfig as EdgeMacroBiasConfig,
    EdgeVolumeProfileConfig as EdgeVolumeProfileConfig,
    EdgeVolatilityRegimeConfig as EdgeVolatilityRegimeConfig,
    EdgeStrategyConfig as EdgeStrategyConfig,
    TradingScheduleConfig as TradingScheduleConfig,
    TriggerCheckerConfig as TriggerCheckerConfig,
    TrailingStopConfig as TrailingStopConfig,
    ScannerConfig as ScannerConfig,
    TimesFMExpectancyGateConfig as TimesFMExpectancyGateConfig,
    TimesFMConfig as TimesFMConfig,
    MT5Config as MT5Config,
    TradingConfig as TradingConfig,
)
from monika.core.config.risk_defaults import (
    DEFAULT_AI_RISK_MULTIPLIER as DEFAULT_AI_RISK_MULTIPLIER,
    DEFAULT_ALLOW_HEDGING as DEFAULT_ALLOW_HEDGING,
    DEFAULT_AUTO_EXECUTE_MIN_CONFIDENCE as DEFAULT_AUTO_EXECUTE_MIN_CONFIDENCE,
    DEFAULT_AUTO_EXECUTE_MIN_CONFLUENCE as DEFAULT_AUTO_EXECUTE_MIN_CONFLUENCE,
    DEFAULT_MAX_DAILY_DRAWDOWN_PERCENT as DEFAULT_MAX_DAILY_DRAWDOWN_PERCENT,
    DEFAULT_MAX_WEEKLY_DRAWDOWN_PERCENT as DEFAULT_MAX_WEEKLY_DRAWDOWN_PERCENT,
    DEFAULT_MIN_RR_RATIO as DEFAULT_MIN_RR_RATIO,
    DEFAULT_VIX_THRESHOLDS as DEFAULT_VIX_THRESHOLDS,
)


class TradingAgentConfig(SubscriptableConfig):
    # Allow explicitly unmanaged top-level extension namespaces (tested by dashboard PUT config),
    # while validating against root-section typos and keeping all operational sub-models extra="forbid".
    model_config = ConfigDict(extra="allow", populate_by_name=True)

    config_version: int | None = Field(default=None, alias="_config_version")
    installation_tier: str | None = Field(default="trial", pattern="^(trial|full|unconfigured)$")
    app_name: str | None = None
    environment: str | None = None
    trading: TradingConfig | None = None
    risk: RiskConfig | None = None
    paper_trading: PaperTradingConfig | None = None
    execution: ExecutionConfig | None = None
    indicators: IndicatorsConfig | None = None
    llm: LLMConfig | None = None
    scheduler: SchedulerConfig | None = None
    ui: UIConfig | None = None
    ui_preferences: UiPreferencesConfig | None = Field(default_factory=UiPreferencesConfig)
    harness: HarnessConfig | None = None
    evals: EvalsConfig | None = None
    benchmark: BenchmarkConfig | None = None
    security: SecurityConfig | None = None
    hitl: HitlConfig | None = None
    database: DatabaseConfig | None = None
    telegram: TelegramConfig | None = None
    guardian: GuardianConfig | None = None
    memory_supervisor: MemorySupervisorConfig | None = None
    observability: ObservabilityConfig | None = Field(default_factory=ObservabilityConfig)
    system: dict[str, Any] | None = Field(default_factory=dict)
    plugins: dict[str, Any] | None = Field(default_factory=dict)
    strategies: dict[str, Any] | None = Field(default_factory=dict)
    timesfm: TimesFMConfig | None = None
    learning: LearningConfig | None = None
    adversarial_check: AdversarialCheckConfig | None = None
    confidence_calibration: ConfidenceCalibrationConfig | None = None
    data_quality: DataQualityConfig | None = None
    ssvp: SsvpConfig | None = None
    news_classification_control: NewsClassificationControlConfig | None = None
    scraping: ScrapingConfig | None = None
    data_sources: DataSourcesConfig | None = None
    notifications: NotificationsConfig | None = None
    cost_tracking: CostTrackingConfig | dict[str, Any] | None = Field(default_factory=CostTrackingConfig)
    data_retention_days: int | DataRetentionDaysConfig | None = None
    backtest: BacktestConfig | None = None
    analysis: AnalysisConfig | None = None
    agent_architecture: AgentArchitectureConfig | None = None
    search: SearchConfig | None = None
    pattern_similarity: PatternSimilarityConfig | None = None
    scenario_tree: ScenarioTreeConfig | None = None
    context_compaction: ContextCompactionConfig | None = None
    gepa_evolution: GepaEvolutionConfig | None = None
    verification_engine: VerificationEngineConfig | None = None
    alpha_discovery: AlphaDiscoveryConfig | None = None
    strategy_synthesis: StrategySynthesisConfig | None = None
    news_classification: NewsClassificationConfig | None = None
    cron: CronConfig | None = None
    workspace: WorkspaceConfig | None = None
    mcp: McpConfig | None = None
    autonomous_orchestrator: AutonomousOrchestratorConfig | None = Field(default_factory=AutonomousOrchestratorConfig)

    @model_validator(mode="after")
    def validate_all_sections(self) -> TradingAgentConfig:
        if self.model_extra:
            import difflib

            known_roots = set(TradingAgentConfig.model_fields.keys()) | {"_config_version"}
            deprecated_roots = {"token_budget", "learning_loop", "claude", "progressive_tools"}
            for extra_key in self.model_extra:
                if extra_key in deprecated_roots:
                    raise ValueError(
                        f"Deprecated root config section '{extra_key}' must be migrated via migrate_config()."
                    )
                close = difflib.get_close_matches(extra_key, known_roots, n=2, cutoff=0.65)
                if close:
                    raise ValueError(f"Unknown root configuration key '{extra_key}' (did you mean {', '.join(close)}?)")

        if self.trading:
            if self.trading.risk:
                RiskConfig.model_validate(self.trading.risk)
            if self.trading.paper_trading:
                PaperTradingConfig.model_validate(self.trading.paper_trading)
            if self.trading.indicators:
                IndicatorsConfig.model_validate(self.trading.indicators)
        if self.risk:
            RiskConfig.model_validate(self.risk)
        if self.paper_trading:
            PaperTradingConfig.model_validate(self.paper_trading)
        if self.execution:
            ExecutionConfig.model_validate(self.execution)
        if self.indicators:
            IndicatorsConfig.model_validate(self.indicators)
        if self.harness:
            HarnessConfig.model_validate(self.harness)
        if self.evals:
            EvalsConfig.model_validate(self.evals)
        if self.benchmark:
            BenchmarkConfig.model_validate(self.benchmark)
        if self.security:
            SecurityConfig.model_validate(self.security)
        if self.hitl:
            HitlConfig.model_validate(self.hitl)
        if self.database:
            DatabaseConfig.model_validate(self.database)
        if self.telegram:
            TelegramConfig.model_validate(self.telegram)
        if self.guardian:
            GuardianConfig.model_validate(self.guardian)
        if self.memory_supervisor:
            MemorySupervisorConfig.model_validate(self.memory_supervisor)
        if self.observability:
            ObservabilityConfig.model_validate(self.observability)
        if self.ui_preferences:
            UiPreferencesConfig.model_validate(self.ui_preferences)
        if self.autonomous_orchestrator:
            AutonomousOrchestratorConfig.model_validate(self.autonomous_orchestrator)
        return self
