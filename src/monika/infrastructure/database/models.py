# ==============================================================================
# File: database/models.py
# ==============================================================================

"""
Model Database untuk AI Trading Agent.
Semua tabel dari spesifikasi dan ekstensi institusional.
Menggunakan SQLAlchemy 2.0 DeclarativeBase dengan pola async.
Backward-compatible facade delegating to `monika.infrastructure.database.domain_models`.
"""

import sys
import types
from typing import Any

from monika.domain.entities.order_status import (
    VALID_ORDER_TRANSITIONS,
    InvalidOrderStateTransitionError,
    OrderStatus,
)
from monika.infrastructure.database.domain_models import (
    ActivityLog,
    AgentSession,
    AgentSessionMessage,
    AssetAnalysis,
    BacktestRun,
    BacktestTrade,
    Base,
    BenchmarkResult,
    BenchmarkRun,
    BondYieldData,
    NUMERIC_MIRROR_REGISTRY,
    enrich_numeric_mirror_dict,
    mirrored_update_columns,
    to_safe_decimal,
    CandidateLesson,
    CentralBankDocument,
    CentralBankRateExpectation,
    ConfluenceFactorOutcome,
    ContextSpillBlob,
    COTReport,
    CronJob,
    CycleEvent,
    CyclePerformance,
    DebateTranscript,
    DecisionMemory,
    DecisionReflection,
    DeliveryRecord,
    DXYData,
    EconomicCalendar,
    EconomicReportDecomposition,
    EquityDrawdownSnapshot,
    FedWatchProbability,
    FundamentalBrief,
    FVGZone,
    HarnessExperienceRecord,
    InterestRate,
    JobDelivery,
    LiquidityZone,
    MacroLiquidityCreditMetric,
    MarketChronicle,
    MT5Signal,
    NewsClassificationOutcome,
    NewsDigest,
    NewsDigestSlice,
    NewsItem,
    Order,
    OrderBlock,
    OrderEvent,
    OrderLog,
    OutboxDelivery,
    PaperTradeRecord,
    PatternScreeningCache,
    PlaybookRuleAttribution,
    Position,
    PrescreenLog,
    PriceOHLCV,
    PriceOHLCVRejected,
    RepairLedger,
    RiskState,
    ScheduledJob,
    SessionStreamIndex,
    SessionToolRecord,
    SRZone,
    StructureBreak,
    SwingPoint,
    SystemConfig,
    IdempotencyInFlight,
    SystemPrompt,
    TechnicalIndicator,
    TelegramConversation,
    TelegramTopicBinding,
    TimesFMForecast,
    TokenUsageLog,
    Trade,
    TradeOutcome,
    TradePlan,
    TradePlanLeg,
    TradeTrigger,
    TradingEvent,
    TradingStateLog,
    TreasuryYield,
    TSVECTOR,
    TSVECTOR_TYPE,
    UserJournalEntry,
    UserMarketIntel,
    UserPreference,
    VIXData,
    _utcnow,
)
import monika.infrastructure.database.domain_models as _dm_pkg
import monika.infrastructure.database.domain_models.analysis as _analysis_mod
import monika.infrastructure.database.domain_models.base as _base_mod
import monika.infrastructure.database.domain_models.benchmark as _benchmark_mod
import monika.infrastructure.database.domain_models.market as _market_mod
import monika.infrastructure.database.domain_models.memory as _memory_mod
import monika.infrastructure.database.domain_models.news as _news_mod
import monika.infrastructure.database.domain_models.numeric_sync as _numeric_sync_mod
import monika.infrastructure.database.domain_models.system as _system_mod
import monika.infrastructure.database.domain_models.trading as _trading_mod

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
    "CycleEvent",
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
    # Numeric Sync
    "NUMERIC_MIRROR_REGISTRY",
    "to_safe_decimal",
    "enrich_numeric_mirror_dict",
    "mirrored_update_columns",
]


class _ModelsFacadeModule(types.ModuleType):
    """Module proxy forwarding attribute mutations to submodules for transparent monkeypatching."""

    def __setattr__(self, name: str, value: Any) -> None:
        super().__setattr__(name, value)
        for submodule in (
            _dm_pkg,
            _base_mod,
            _market_mod,
            _trading_mod,
            _analysis_mod,
            _news_mod,
            _memory_mod,
            _system_mod,
            _benchmark_mod,
            _numeric_sync_mod,
        ):
            if hasattr(submodule, name):
                setattr(submodule, name, value)


_current_mod = sys.modules[__name__]
_proxy_mod = _ModelsFacadeModule(__name__, __doc__)
_proxy_mod.__dict__.update(_current_mod.__dict__)
sys.modules[__name__] = _proxy_mod
