"""
Modular domain model package.
Re-exports models partitioned by functional domain:
- base: Base declarative class & timestamp helpers
- news: News items, digests, economic calendar
- market: Price, indicators, SMC zones, yields, macro metrics
- analysis: Briefs, asset analysis, prescreen, performance
- trading: Positions, orders, outcomes, trade plans, backtests
- memory: Reflections, lessons, chronicle, user market intel
- system: Events, tokens, system config, sessions, scheduler
"""

from monika.infrastructure.database.domain_models.agents import (
    AgentGroupMessage,
    AgentMemory,
    AgentTaskReport,
    SkillConsumerBinding,
)
from monika.infrastructure.database.domain_models.analysis import (
    AssetAnalysis,
    ConfluenceFactorOutcome,
    CyclePerformance,
    DebateTranscript,
    FundamentalBrief,
    PlaybookRuleAttribution,
    PrescreenLog,
    TimesFMForecast,
)
from monika.infrastructure.database.domain_models.base import (
    TSVECTOR,
    TSVECTOR_TYPE,
    Base,
    _utcnow,
)
from monika.infrastructure.database.domain_models.benchmark import (
    BenchmarkResult,
    BenchmarkRun,
)
from monika.infrastructure.database.domain_models.market import (
    BondYieldData,
    CentralBankDocument,
    CentralBankRateExpectation,
    COTReport,
    DXYData,
    EconomicReportDecomposition,
    FedWatchProbability,
    FVGZone,
    InterestRate,
    LiquidityZone,
    MacroLiquidityCreditMetric,
    OrderBlock,
    PatternScreeningCache,
    PriceOHLCV,
    PriceOHLCVRejected,
    SRZone,
    StructureBreak,
    SwingPoint,
    TechnicalIndicator,
    TreasuryYield,
    VIXData,
)
from monika.infrastructure.database.domain_models.memory import (
    CandidateLesson,
    ContextSpillBlob,
    CycleEventRecord,
    DecisionMemory,
    DecisionReflection,
    HarnessExperienceRecord,
    MarketChronicle,
    UserMarketIntel,
)
from monika.infrastructure.database.domain_models.news import (
    EconomicCalendar,
    NewsClassificationOutcome,
    NewsDigest,
    NewsDigestSlice,
    NewsItem,
)
from monika.infrastructure.database.domain_models.numeric_sync import (
    NUMERIC_MIRROR_REGISTRY,
    enrich_numeric_mirror_dict,
    mirrored_update_columns,
    to_safe_decimal,
)
from monika.infrastructure.database.domain_models.system import (
    ActivityLog,
    AgentSession,
    AgentSessionMessage,
    CronJob,
    DeliveryRecord,
    IdempotencyInFlight,
    JobDelivery,
    OutboxDelivery,
    RepairLedger,
    RiskState,
    ScheduledJob,
    SessionStreamIndex,
    SessionToolRecord,
    SystemConfig,
    SystemPrompt,
    TelegramConversation,
    TelegramTopicBinding,
    TokenUsageLog,
    TradingEvent,
    UserJournalEntry,
    UserPreference,
)
from monika.infrastructure.database.domain_models.trading import (
    BacktestRun,
    BacktestTrade,
    EquityDrawdownSnapshot,
    InvalidOrderStateTransitionError,
    MT5Signal,
    Order,
    OrderEvent,
    OrderLog,
    OrderStatus,
    PaperTradeRecord,
    Position,
    Trade,
    TradeCloseOutbox,
    TradeOutcome,
    TradePlan,
    TradePlanLeg,
    TradeTrigger,
    TradingStateLog,
    VALID_ORDER_TRANSITIONS,
)
from monika.infrastructure.database.domain_models.custom_indicators import CustomIndicator
from monika.infrastructure.database.domain_models.custom_strategies import CustomStrategy
from monika.infrastructure.database.domain_models.strategy_catalog import (
    DiscoveryTrialsLedger,
    StrategyCatalog,
)
from monika.infrastructure.database.domain_models.orchestration import (
    AgentDirective,
    AgentFeedbackRecord,
    AutonomousIncident,
    OrchestrationLease,
    ProactiveProposal,
)
from monika.infrastructure.database.domain_models.remote_nodes import (
    AccountExecutionLease,
    OnboardingState,
    PairedDevice,
    PairingChallenge,
)
from monika.infrastructure.database.domain_models.runtime_stores import (
    CronDelivery,
    Mission,
    MissionEvent,
    SessionWalBlob,
    SessionWalEntry,
    SharedTask,
    SubagentRun,
    TaskHistory,
    TurnJournalEntry,
    WebhookNonce,
)
from monika.infrastructure.database.domain_models.workspace import ChartDrawing

__all__ = [
    # Base
    "Base",
    "_utcnow",
    "TSVECTOR",
    "TSVECTOR_TYPE",
    # News
    "NewsItem",
    "NewsDigest",
    "NewsDigestSlice",
    "EconomicCalendar",
    "NewsClassificationOutcome",
    # Market
    "TreasuryYield",
    "InterestRate",
    "FedWatchProbability",
    "CentralBankRateExpectation",
    "COTReport",
    "VIXData",
    "DXYData",
    "BondYieldData",
    "EconomicReportDecomposition",
    "CentralBankDocument",
    "MacroLiquidityCreditMetric",
    "PriceOHLCV",
    "PriceOHLCVRejected",
    "TechnicalIndicator",
    "SwingPoint",
    "SRZone",
    "LiquidityZone",
    "FVGZone",
    "OrderBlock",
    "StructureBreak",
    "PatternScreeningCache",
    # Analysis
    "FundamentalBrief",
    "AssetAnalysis",
    "PrescreenLog",
    "CyclePerformance",
    "ConfluenceFactorOutcome",
    "PlaybookRuleAttribution",
    "TimesFMForecast",
    "DebateTranscript",
    # Trading
    "Trade",
    "TradeTrigger",
    "MT5Signal",
    "Order",
    "OrderEvent",
    "Position",
    "TradeOutcome",
    "PaperTradeRecord",
    "EquityDrawdownSnapshot",
    "TradePlan",
    "TradePlanLeg",
    "OrderLog",
    "TradingStateLog",
    "BacktestRun",
    "BacktestTrade",
    "OrderStatus",
    "VALID_ORDER_TRANSITIONS",
    "InvalidOrderStateTransitionError",
    # Memory
    "MarketChronicle",
    "DecisionReflection",
    "DecisionMemory",
    "CandidateLesson",
    "ContextSpillBlob",
    "UserMarketIntel",
    "CycleEventRecord",
    "HarnessExperienceRecord",
    # System
    "RiskState",
    "TelegramConversation",
    "TelegramTopicBinding",
    "ActivityLog",
    "TradingEvent",
    "TokenUsageLog",
    "SystemConfig",
    "IdempotencyInFlight",
    "SystemPrompt",
    "AgentSession",
    "AgentSessionMessage",
    "UserPreference",
    "UserJournalEntry",
    "CronJob",
    "OutboxDelivery",
    "DeliveryRecord",
    "SessionToolRecord",
    "RepairLedger",
    "ScheduledJob",
    "JobDelivery",
    "SessionStreamIndex",
    # Benchmark
    "BenchmarkRun",
    "BenchmarkResult",
    # Agents (Workspace 1 Rooms, Memories & Skill Consumers)
    "AgentGroupMessage",
    "AgentTaskReport",
    "AgentMemory",
    "SkillConsumerBinding",
    # Autonomous Executive Orchestration Control Plane (0012)
    "AgentDirective",
    "AgentFeedbackRecord",
    "AutonomousIncident",
    "OrchestrationLease",
    "ProactiveProposal",
    # Numeric Sync
    "NUMERIC_MIRROR_REGISTRY",
    "to_safe_decimal",
    "enrich_numeric_mirror_dict",
    "mirrored_update_columns",
    # Workspace
    "ChartDrawing",
    "CustomIndicator",
    "CustomStrategy",
    # Remote Nodes & Onboarding
    "AccountExecutionLease",
    "OnboardingState",
    "PairedDevice",
    "PairingChallenge",
    # Wave 4 Unified Runtime Stores
    "CronDelivery",
    "Mission",
    "MissionEvent",
    "SessionWalBlob",
    "SessionWalEntry",
    "SharedTask",
    "SubagentRun",
    "TaskHistory",
    "TurnJournalEntry",
    "TradeCloseOutbox",
    "DiscoveryTrialsLedger",
    "StrategyCatalog",
    "WebhookNonce",
]
