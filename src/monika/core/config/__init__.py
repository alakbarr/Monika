"""
Monika Core Configuration Package.

Provides strongly-typed configuration schemas, atomic round-trip YAML persistence,
fail-closed environment variable guards, schema migrations, and hot-reload event bus.
"""

from monika.core.config.atomic_writer import AtomicConfigWriter
from monika.core.config.config_manager import ConfigManager
from monika.core.config.env_file_manager import EnvFileManager
from monika.core.config.hot_reload import ConfigReloader, RiskParameterReloader
from monika.core.config.migrations import (
    CURRENT_CONFIG_VERSION,
    get_config_version,
    migrate_config,
    migrate_settings,
    require_parseable_config,
)
from monika.core.config.schemas import (
    DatabaseConfig,
    ExecutionConfig,
    IBKRConfig,
    IndicatorsConfig,
    LLMConfig,
    MemorySupervisorConfig,
    PaperTradingConfig,
    RiskConfig,
    SchedulerConfig,
    SecurityConfig,
    TelegramConfig,
    TradingAgentConfig,
    TradingConfig,
)
from monika.core.config.security import BLOCKED_ENV_VARS, validate_env_mutation
from monika.core.config.settings import (
    DEFAULT_GRADUATION_MIN_TRADES,
    DEFAULT_GRADUATION_MIN_WIN_RATE_PCT,
    VALID_EXECUTION_ADAPTERS,
    PaperGraduationThresholds,
    get_paper_graduation_thresholds,
    get_paper_trading_config,
    is_explicit_paper_mode,
    is_live_broker_account_payload,
    is_placeholder_secret,
    load_settings,
    resolve_config_path,
    resolve_execution_adapter_type,
)
from monika.core.config.strategy_profiles import (
    STRATEGY_PROFILES,
    StrategyProfileService,
    StrategyProfileSpec,
)
from monika.core.config.trading_mode import (
    TradingModeSpec,
    resolve_trading_mode,
)

__all__ = [
    # Settings loading
    "DEFAULT_GRADUATION_MIN_TRADES",
    "DEFAULT_GRADUATION_MIN_WIN_RATE_PCT",
    "VALID_EXECUTION_ADAPTERS",
    "PaperGraduationThresholds",
    "get_paper_graduation_thresholds",
    "is_explicit_paper_mode",
    "is_live_broker_account_payload",
    "is_placeholder_secret",
    "load_settings",
    "get_paper_trading_config",
    "resolve_config_path",
    "resolve_execution_adapter_type",
    "STRATEGY_PROFILES",
    "StrategyProfileService",
    "StrategyProfileSpec",
    "TradingModeSpec",
    "resolve_trading_mode",
    # Schemas
    "TradingAgentConfig",
    "TradingConfig",
    "RiskConfig",
    "PaperTradingConfig",
    "SecurityConfig",
    "DatabaseConfig",
    "TelegramConfig",
    "MemorySupervisorConfig",
    "ExecutionConfig",
    "IBKRConfig",
    "IndicatorsConfig",
    "LLMConfig",
    "SchedulerConfig",
    # Atomic writing and persistence
    "AtomicConfigWriter",
    "EnvFileManager",
    # Hot reload and supervisor
    "ConfigManager",
    "ConfigReloader",
    "RiskParameterReloader",
    # Security guards
    "BLOCKED_ENV_VARS",
    "validate_env_mutation",
    # Migrations
    "CURRENT_CONFIG_VERSION",
    "get_config_version",
    "migrate_config",
    "migrate_settings",
    "require_parseable_config",
]
