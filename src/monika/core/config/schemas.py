"""
Pydantic Schemas for strongly-typed configuration validation (H6, M-3, M-4, Wave 5 strict extra='forbid').
"""

from __future__ import annotations

from typing import Any, Literal, Union

from pydantic import BaseModel, ConfigDict, Field, SecretStr, model_validator

from monika.core.config.risk_defaults import (
    DEFAULT_AI_RISK_MULTIPLIER,
    DEFAULT_ALLOW_HEDGING,
    DEFAULT_AUTO_EXECUTE_MIN_CONFIDENCE,
    DEFAULT_AUTO_EXECUTE_MIN_CONFLUENCE,
    DEFAULT_MAX_DAILY_DRAWDOWN_PERCENT,
    DEFAULT_MAX_WEEKLY_DRAWDOWN_PERCENT,
    DEFAULT_MIN_RR_RATIO,
    DEFAULT_VIX_THRESHOLDS,
)


class SubscriptableConfig(BaseModel):
    """Strict dictionary-subscriptable Pydantic configuration base model."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    @staticmethod
    def _resolve_attr_name(item: str) -> str:
        return "config_version" if item == "_config_version" else item

    def __getitem__(self, item: str) -> Any:
        attr = self._resolve_attr_name(item)
        try:
            return getattr(self, attr)
        except AttributeError as exc:
            raise KeyError(item) from exc

    def __contains__(self, item: str) -> bool:
        attr = self._resolve_attr_name(item)
        return hasattr(self, attr) and getattr(self, attr) is not None

    def get(self, item: str, default: Any = None) -> Any:
        attr = self._resolve_attr_name(item)
        val = getattr(self, attr, default)
        return val if val is not None else default

    def keys(self) -> list[str]:
        return [k for k, v in self if v is not None]

    def values(self) -> list[Any]:
        return [v for _k, v in self if v is not None]

    def items(self) -> list[tuple[str, Any]]:
        return [(k, v) for k, v in self if v is not None]


class VixThresholdsConfig(SubscriptableConfig):
    normal: float = Field(default=float(DEFAULT_VIX_THRESHOLDS["normal"]), ge=5.0, le=100.0)
    caution: float = Field(default=float(DEFAULT_VIX_THRESHOLDS["caution"]), ge=5.0, le=100.0)
    defensive: float = Field(default=float(DEFAULT_VIX_THRESHOLDS["defensive"]), ge=5.0, le=100.0)
    pause: float = Field(default=float(DEFAULT_VIX_THRESHOLDS["pause"]), ge=5.0, le=120.0)

    @model_validator(mode="after")
    def validate_ascending_thresholds(self) -> VixThresholdsConfig:
        if not (self.normal < self.caution < self.defensive < self.pause):
            raise ValueError(
                "vix_thresholds must be strictly ascending: normal < caution < defensive < pause "
                f"(got {self.normal}, {self.caution}, {self.defensive}, {self.pause})"
            )
        return self


class FlashCrashSymbolRuleConfig(SubscriptableConfig):
    atr_multiplier: float = Field(default=5.0, gt=0.0)
    min_pct_move: float = Field(default=2.0, gt=0.0)


class FlashCrashConfig(SubscriptableConfig):
    enabled: bool = True
    lookback_minutes: int = Field(default=15, ge=1, le=1440)
    cooldown_minutes: int = Field(default=30, ge=1, le=10080)
    check_interval_seconds: int = Field(default=30, ge=1, le=3600)
    default_atr_multiplier: float = Field(default=5.0, gt=0.0)
    default_min_pct_move: float = Field(default=2.0, gt=0.0)
    symbol_rules: dict[str, FlashCrashSymbolRuleConfig] | None = Field(default_factory=dict)


class VolatilityParityConfig(SubscriptableConfig):
    enabled: bool = False


class RiskConfig(SubscriptableConfig):
    risk_percent_per_trade: float | None = Field(default=1.0, ge=0.1, le=5.0)
    max_risk_per_trade_percent: float | None = Field(default=None, ge=0.1, le=5.0)
    risk_per_trade_pct: float | None = Field(default=None, ge=0.1, le=5.0)
    max_risk_per_trade_pct: float | None = Field(default=None, ge=0.1, le=5.0)
    max_risk_amount_usd: float | None = Field(default=1000.0, ge=0.0)
    dynamic_risk_scaling: bool | None = True
    dynamic_risk_min_pct: float | None = Field(default=0.25, ge=0.05, le=5.0)
    dynamic_risk_max_pct: float | None = Field(default=1.0, ge=0.1, le=5.0)
    dynamic_risk_lookback_trades: int | None = Field(default=20, ge=1, le=500)
    max_daily_drawdown_percent: float | None = Field(default=DEFAULT_MAX_DAILY_DRAWDOWN_PERCENT, ge=0.5, le=15.0)
    max_weekly_drawdown_percent: float | None = Field(default=DEFAULT_MAX_WEEKLY_DRAWDOWN_PERCENT, ge=1.0, le=25.0)
    daily_rollover_utc_hour: int | None = Field(default=21, ge=0, le=23)
    strategy_min_sample_size: int | None = Field(default=50, ge=1)
    min_verifiable_confluence: int | None = Field(default=4, ge=0, le=20)
    max_lot_per_symbol: float | None = Field(default=1.0, gt=0.0, le=100.0)
    max_daily_sl_hits: int | None = Field(default=3, ge=1, le=50)
    intraday_range_strategy_enabled: bool | None = True
    adr_baseline_lookback_days: int | None = Field(default=20, ge=1, le=365)
    strict_structural_mapping: bool | None = True
    structural_snap_tolerance_atr_mult: float | None = Field(default=0.4, ge=0.0, le=5.0)
    adr_lookback_days_fx: int | None = Field(default=5, ge=1, le=90)
    adr_lookback_days_247: int | None = Field(default=7, ge=1, le=90)
    intraday_tp_min_adr_pct: float | None = Field(default=0.4, gt=0.0, le=5.0)
    intraday_tp_max_adr_pct: float | None = Field(default=0.9, gt=0.0, le=5.0)
    intraday_max_sl_adr_pct: float | None = Field(default=0.75, gt=0.0, le=5.0)
    intraday_adr_band_tolerance_pct: float | None = Field(default=0.15, ge=0.0, le=1.0)
    max_position_holding_hours_intraday: int | None = Field(default=30, ge=1, le=720)
    min_sl_atr_multiplier_by_symbol: dict[str, float] | None = None
    max_concurrent_positions: int | None = Field(default=5, ge=1, le=50)
    us_equity_max_concurrent: int | None = Field(default=12, ge=0, le=30)
    metals_max_concurrent: int | None = Field(default=2, ge=1, le=6)
    metals_risk_multiplier: float | None = Field(default=1.5, ge=0.5, le=3.0)
    ai_risk_multiplier: float | None = Field(default=DEFAULT_AI_RISK_MULTIPLIER, ge=0.1, le=1.5)
    slot_decay_weights: list[float] | None = None
    max_portfolio_heat_pct: float | None = Field(default=4.0, ge=0.5, le=25.0)
    max_daily_trades: int | None = Field(default=10, ge=1, le=100)
    correlation_limit: int | None = Field(default=3, ge=1, le=50)
    news_window_minutes: int | None = Field(default=15, ge=0, le=240)
    post_loss_cooldown_minutes: int | None = Field(default=120, ge=0, le=1440)
    post_sl_cooldown_hours: float | None = Field(default=2.0, ge=0.0, le=72.0)
    consecutive_loss_pause_threshold: int | None = Field(default=3, ge=1, le=20)
    max_consecutive_losses_per_symbol: int | None = Field(default=3, ge=1, le=20)
    suspension_hours_after_consecutive_losses: int | None = Field(default=12, ge=1, le=168)
    min_rr_ratio: float | None = Field(default=DEFAULT_MIN_RR_RATIO, ge=0.5, le=10.0)
    daily_drawdown_limit: float | None = Field(default=None, ge=0.5, le=15.0)
    vix_risk_adjustment: bool | None = True
    vix_thresholds: VixThresholdsConfig | None = None
    confluence_verifier_enabled: bool | None = True
    max_score_discrepancy_allowed: int | None = Field(default=3, ge=0, le=20)
    max_score_discrepancy_by_symbol: dict[str, int | float] | None = None
    max_spread_points: dict[str, float] | None = None
    flash_crash: FlashCrashConfig | None = None
    max_positions_per_factor_family: int | None = Field(default=None, ge=1, le=50)
    metals_breakout_max_concurrent: int | None = Field(default=1, ge=0, le=10)
    metals_trend_max_concurrent: int | None = Field(default=1, ge=0, le=10)
    is_cent_account: bool | None = False
    broker_timezone: str | None = Field(default="America/New_York", min_length=1, max_length=64)
    broker_rollover_hour: int | None = Field(default=17, ge=0, le=23)
    correlation_rolling_days: int | None = Field(default=30, ge=5, le=365)
    correlation_threshold: float | None = Field(default=0.65, gt=0.0, le=1.0)
    volatility_parity: VolatilityParityConfig | None = None
    min_edge_to_slippage_ratio: float | None = Field(default=1.1, ge=0.1, le=20.0)
    slippage_sandbox_enabled: bool | None = True
    min_risk_multiplier_floor: float | None = Field(default=0.20, ge=0.05, le=1.0)
    min_margin_level_pct: float | None = Field(default=200.0, ge=0.0, le=5000.0)


class PaperTradingConfig(SubscriptableConfig):
    enabled: bool | None = True
    initial_balance: float | None = Field(default=10000.0, ge=1.0)
    allow_offline_spread_skip: bool | None = False
    streak_loss_policy: str | None = Field(default="warn_and_scale", pattern="^(warn_and_scale|disabled|strict|block)$")
    pause_system_on_daily_sl_limit: bool | None = False
    streak_risk_scale_factor: float | None = Field(default=0.5, ge=0.1, le=1.0)
    suspension_hours: int | None = Field(default=12, ge=1, le=168)
    tp_detection_method: str | None = Field(default="close_price")
    realistic_sl_tp_conflict: str | None = Field(default="sl_wins")
    max_paper_trade_holding_hours: float | None = Field(default=24.0, ge=1.0)
    spread_realistic_multiplier: float | None = Field(default=2.0, ge=0.0)
    spread_multipliers: dict[str, float] | None = None
    min_trades_for_live: int | None = Field(default=None, ge=0)
    min_win_rate_for_live: float | None = Field(default=None, ge=0.0, le=1.0)


class TaskRoleConfig(SubscriptableConfig):
    primary: str
    provider: Union[str, dict[str, Any]] | None = None
    fallback_1: str | None = None
    fallback_2: str | None = None
    fallback_3: str | None = None
    fallback_4: str | None = None
    fallback_5: str | None = None
    fallback_6: str | None = None
    fallback_7: str | None = None
    fallback_8: str | None = None
    fallback: Union[list[str], str] | None = None
    fallbacks: list[str] | None = None
    max_cost_per_call: float | None = None
    max_turn_cost_usd: float | None = Field(default=None, ge=0.0)
    max_wall_clock_seconds: float | None = Field(default=None, ge=0.0)
    per_model_timeout_seconds: float | None = Field(default=None, ge=1.0)
    max_tokens: int | None = Field(default=8192, ge=256, le=131072)
    max_tool_turns: int | None = Field(default=15, ge=1, le=100)
    temperature: float | None = Field(default=0.0, ge=0.0, le=2.0)
    thinking: Any | None = None
    thinking_budget: int | None = Field(default=None, ge=0)
    batch_size: int | None = Field(default=None, ge=1)


class SmallRolesAnchorConfig(SubscriptableConfig):
    enabled: bool = Field(default=True, description="Enable shared static anchor system for small-prompt roles")
    opt_out_roles: list[str] = Field(default_factory=list, description="Roles excluded from shared static anchor")


class CacheWarmingConfig(SubscriptableConfig):
    enabled: bool = Field(default=True, description="Enable economic background cache warming")
    min_savings_threshold_usd: float = Field(
        default=0.05, ge=0.0, description="Minimum expected savings to trigger warm"
    )


class CycleBudgetConfig(SubscriptableConfig):
    enforce: bool = Field(default=True, description="Enforce per-cycle AI cost and token ceilings")
    max_cycle_cost_usd: float | None = Field(default=None, ge=0.0)
    max_cycle_tokens: int | None = Field(default=None, ge=0)


class CostBucketConfig(SubscriptableConfig):
    enforce: bool = Field(default=True, description="Enable budget circuit breaker for this bucket")
    daily_budget_usd: float | None = Field(default=3.0, ge=0.0)
    weekly_budget_usd: float | None = Field(default=18.0, ge=0.0)
    monthly_budget_usd: float | None = Field(default=60.0, ge=0.0)


class CostTrackingConfig(SubscriptableConfig):
    enforce: bool = Field(default=True, description="Master toggle for budget circuit breaker enforcement")
    daily_budget_usd: float | None = Field(default=3.0, ge=0.0)
    weekly_budget_usd: float | None = Field(default=18.0, ge=0.0)
    monthly_budget_usd: float | None = Field(default=60.0, ge=0.0)
    alert_threshold_pct: float = Field(default=80.0, ge=0.0, le=100.0)
    daily_anthropic_limit: int = Field(default=10_000_000, ge=0)
    daily_gemini_limit: int = Field(default=4_000_000, ge=0)
    trading: CostBucketConfig | None = None
    general: CostBucketConfig | None = None


class LLMConfig(SubscriptableConfig):
    default_model: str | None = None
    default_provider: str | None = None
    embedding_model: str | None = None
    active_profile: str | None = None
    daily_token_budget: int | None = Field(default=None, ge=0)
    task_roles: dict[str, TaskRoleConfig] | None = None
    providers: dict[str, Any] | None = None
    model_catalog: dict[str, Any] | None = None
    credential_pool: dict[str, Any] | None = None
    per_turn_timeout_seconds: float | None = Field(default=360.0, ge=5.0, le=600.0)
    stage_timeout_seconds: float | None = Field(default=900.0, ge=5.0)
    chat_sticky_model: bool | None = Field(
        default=True, description="Keep model affinity consistent across chat turns to maximize KV cache reuse"
    )
    small_roles_anchor: SmallRolesAnchorConfig | None = Field(default_factory=SmallRolesAnchorConfig)
    cache_warming: CacheWarmingConfig | None = Field(default_factory=CacheWarmingConfig)
    cycle_budget: CycleBudgetConfig | None = Field(default_factory=CycleBudgetConfig)


class SchedulerConfig(SubscriptableConfig):
    cycle_interval_hours: float | None = Field(default=8.0, ge=0.1, le=72.0)
    news_check_minutes: int | None = Field(default=5, ge=1, le=120)
    trigger_check_minutes: int | None = Field(default=2, ge=1, le=60)
    cron_expression: str | None = Field(default=None)
    position_guardian_threat_policy: Literal["approval_then_tighten", "auto_tighten_sl", "advisory_only"] = (
        "approval_then_tighten"
    )


class IBKRConfig(SubscriptableConfig):
    """Interactive Brokers TWS / IB Gateway configuration (paper port 7497 default, live blocked by default)."""

    enabled: bool = False
    host: str = "127.0.0.1"
    port: int = Field(default=7497, ge=1, le=65535)
    client_id: int = Field(default=1, ge=0, le=999999)
    account: str = ""
    timeout_seconds: float = Field(default=15.0, ge=1.0, le=120.0)
    fill_wait_timeout_seconds: float = Field(default=10.0, ge=0.5, le=120.0)
    allow_live_ports: bool = False
    require_bracket_sl: bool = True
    max_active_tickers: int = Field(default=32, ge=1, le=100)


class ExecutionConfig(SubscriptableConfig):
    max_price_staleness_seconds: int | None = Field(default=120, ge=5, le=3600)
    max_analysis_age_for_execute_minutes: int | None = Field(default=30, ge=1, le=1440)
    max_analysis_age_hours: float | None = Field(default=0.5, ge=0.1, le=72.0)
    max_brief_age_hours: float | None = Field(default=12.0, ge=0.5, le=168.0)
    adapter_type: str | None = "live"
    remote_gateway_url: str | None = "http://127.0.0.1:8080"
    remote_gateway_token: SecretStr | None = None
    mt5_common_dir: str | None = ""
    mt5_linux_host: str | None = "127.0.0.1"
    mt5_linux_port: int | None = Field(default=18812, ge=1024, le=65535)
    max_spread_multiplier: dict[str, Any] | None = None
    force_live_override: bool | None = False
    ibkr: IBKRConfig | None = None


class IndicatorsConfig(SubscriptableConfig):
    ma_periods: list[int] | None = Field(default_factory=lambda: [20, 50, 200])
    rsi_period: int | None = Field(default=14, ge=2, le=100)
    stochastic_k: int | None = Field(default=14, ge=2, le=100)
    stochastic_d: int | None = Field(default=3, ge=1, le=50)
    macd_fast: int | None = Field(default=12, ge=1, le=100)
    macd_slow: int | None = Field(default=26, ge=1, le=200)
    macd_signal: int | None = Field(default=9, ge=1, le=100)
    bollinger_period: int | None = Field(default=20, ge=2, le=100)
    bollinger_std: float | None = Field(default=2.0, ge=0.5, le=5.0)
    swing_window: int | None = Field(default=5, ge=1, le=50)
    sr_tolerance: float | None = Field(default=0.002, ge=0.0001, le=0.05)
    sr_min_touches: int | None = Field(default=2, ge=1, le=10)


class PositionReviewConfig(SubscriptableConfig):
    auto_close_on_invalidation: bool = True
    auto_close_min_holding_hours: float = Field(default=2.0, ge=0.0)
    auto_close_max_loss_pct: float = Field(default=0.5, ge=0.0, le=100.0)
    auto_close_require_negative_pnl: bool = True


class PositionGuardianConfig(SubscriptableConfig):
    enabled: bool = True
    strategy: str = "close_before_news"
    close_if_near_event_minutes: int = Field(default=15, ge=0, le=1440)
    check_interval_seconds: int = Field(default=300, ge=1, le=86400)
    warning_minutes: int = Field(default=30, ge=0, le=1440)
    impact_levels: list[str] = Field(default_factory=lambda: ["high"])


class WeekendManagementConfig(SubscriptableConfig):
    enabled: bool = True
    strategy: str = "close_if_profitable"
    gap_protection_hours: int = Field(default=2, ge=0, le=48)
    exempted_symbols: list[str] = Field(default_factory=lambda: ["BTCUSD"])
    profit_threshold_pct: float = Field(default=0.5, ge=0.0, le=100.0)
    alert_hour_utc: int = Field(default=17, ge=0, le=23)
    auto_close_friday_positions: bool = False


class SignalArbitrationConfig(SubscriptableConfig):
    enabled: bool = True
    concordant_boost_conf: float = Field(default=0.05, ge=0.0, le=1.0)
    concordant_risk_multiplier: float = Field(default=1.0, gt=0.0)
    max_risk_multiplier: float = Field(default=1.25, gt=0.0)
    quant_priority_risk_multiplier: float = Field(default=0.7, gt=0.0)
    min_quant_confidence_for_trend_override: float = Field(default=0.75, ge=0.0, le=1.0)
    vix_defensive_override_threshold: float = Field(default=35.0, ge=5.0, le=120.0)
    empirical_joint_pooling: bool = True
    min_sample_size: int = Field(default=50, ge=1)


class EdgeStatsTrackerConfig(SubscriptableConfig):
    min_sample_size: int = Field(default=20, ge=1)
    min_profit_factor: float = Field(default=1.0, ge=0.0)
    review_days_back: int = Field(default=60, ge=1)


class EdgeTrendTrailingConfig(SubscriptableConfig):
    sl_atr_multiplier: float = Field(default=1.5, gt=0.0)
    tp_sl_multiplier: float = Field(default=2.5, gt=0.0)
    use_adr_cap: bool = True
    max_tp_adr_multiple: float = Field(default=1.5, gt=0.0)


class EdgeGapFadeConfig(SubscriptableConfig):
    enabled: bool = True
    min_gap_pips: dict[str, float] | None = None
    assumed_spread_pips: dict[str, float] | None = None
    assumed_slippage_pips: float = Field(default=0.5, ge=0.0)
    max_hold_minutes: int = Field(default=60, ge=1)


class EdgeTsmMomentumConfig(SubscriptableConfig):
    enabled: bool = True
    lookbacks_days: list[int] = Field(default_factory=lambda: [63, 126, 252])


class EdgeXauTrendEngineConfig(SubscriptableConfig):
    enabled: bool = True
    ema_fast: int = Field(default=20, ge=1)
    ema_slow: int = Field(default=50, ge=1)
    donchian_period: int = Field(default=20, ge=1)


class EdgeBtcDonchianBreakoutConfig(SubscriptableConfig):
    enabled: bool = True
    donchian_period: int = Field(default=20, ge=1)
    volume_zscore_min: float = Field(default=1.5)
    size_multiplier: float = Field(default=0.6, gt=0.0)


class EdgeXtiPairsReadinessConfig(SubscriptableConfig):
    enabled: bool = True
    brent_symbol: str = "XBRUSD"
    lookback_bars: int = Field(default=60, ge=2)
    z_entry_threshold: float = Field(default=2.0, gt=0.0)
    z_tp_target: float = Field(default=0.5, ge=0.0)
    z_sl_threshold: float = Field(default=3.0, gt=0.0)
    max_hold_minutes: int = Field(default=14400, ge=1)
    adf_max_pvalue: float = Field(default=0.15, ge=0.0, le=1.0)


class EdgeLiquiditySweepConfig(SubscriptableConfig):
    enabled: bool = True
    asian_session_start_utc: int = Field(default=0, ge=0, le=23)
    asian_session_end_utc: int = Field(default=8, ge=0, le=23)


class EdgeMacroBiasConfig(SubscriptableConfig):
    enabled: bool = True
    strong_misalignment_threshold: float = Field(default=0.8, ge=0.0)
    yield_lookback_days: int = Field(default=5, ge=1)


class EdgeVolumeProfileConfig(SubscriptableConfig):
    enabled: bool = True
    profile_lookback_bars: int = Field(default=30, ge=1)
    value_area_pct: float = Field(default=0.7, gt=0.0, le=1.0)


class EdgeVolatilityRegimeConfig(SubscriptableConfig):
    enabled: bool = True
    chop_atr_percentile_max: int = Field(default=25, ge=0, le=100)
    lookback_bars: int = Field(default=20, ge=1)


class EdgeStrategyConfig(SubscriptableConfig):
    signal_cooldown_seconds: int = Field(default=3600, ge=0)
    macro_gate_exempt_strategies: list[str] = Field(default_factory=lambda: ["gap_fade"])
    stats_tracker: EdgeStatsTrackerConfig | None = None
    swap_modeling_enabled: bool = True
    trend_trailing: EdgeTrendTrailingConfig | None = None
    gap_fade: EdgeGapFadeConfig | None = None
    tsm_momentum: EdgeTsmMomentumConfig | None = None
    xau_trend_engine: EdgeXauTrendEngineConfig | None = None
    btc_donchian_breakout: EdgeBtcDonchianBreakoutConfig | None = None
    xti_pairs_readiness: EdgeXtiPairsReadinessConfig | None = None
    liquidity_sweep: EdgeLiquiditySweepConfig | None = None
    macro_bias: EdgeMacroBiasConfig | None = None
    volume_profile: EdgeVolumeProfileConfig | None = None
    volatility_regime: EdgeVolatilityRegimeConfig | None = None
    strategies: dict[str, Any] | None = None


class TradingScheduleConfig(SubscriptableConfig):
    weekend_btc_only_mode: bool = True
    min_reanalysis_minutes: int = Field(default=30, ge=1)
    analysis_cycle_hours: float = Field(default=8.0, ge=0.1)
    trigger_check_minutes: int = Field(default=2, ge=1)
    news_check_minutes: int = Field(default=5, ge=1)
    price_fetch_minutes: int = Field(default=2, ge=1)
    scraper_stagger_seconds: int = Field(default=10, ge=0)
    max_news_reruns_per_day: int = Field(default=8, ge=0)
    warmup_timeout_seconds: int = Field(default=360, ge=1)
    timezone: str = "Asia/Jakarta"
    cycle_times_local: list[str] = Field(default_factory=list)
    session_trigger_enabled: bool = False
    daily_report_time_local: str = "08:00"
    weekly_report_weekday: int = Field(default=5, ge=0, le=6)
    run_immediately_on_first_start: bool = False
    catch_up_missed_cycles: bool = True
    catch_up_overdue_multiplier: float = Field(default=1.5, gt=0.0)
    cron_expression: str | None = None


class TriggerCheckerConfig(SubscriptableConfig):
    max_trigger_age_hours: float = Field(default=18.0, ge=0.1)
    auto_close_on_invalidation: bool = False


class TrailingStopConfig(SubscriptableConfig):
    enabled: bool = True
    breakeven_atr_multiple: float = Field(default=1.8, ge=0.0)
    trail_atr_multiple: float = Field(default=1.8, ge=0.0)
    timeframe: str = "H1"
    check_interval_minutes: int = Field(default=5, ge=1)


class TimesFMExpectancyGateConfig(SubscriptableConfig):
    enabled: bool = True
    min_probabilistic_expectancy: float = Field(default=1.05, ge=0.0)
    default_horizon_steps: int = Field(default=6, ge=1)
    noise_cone_buffer_ratio: float = Field(default=0.2, ge=0.0, le=1.0)


class TimesFMConfig(SubscriptableConfig):
    enabled: bool = True
    mode: str = "sidecar"
    autospawn: bool = True
    sidecar_url: str = "http://127.0.0.1:8002"
    sidecar_timeout: float = Field(default=3.0, gt=0.0)
    device: str = "cpu"
    model_id: str = "google/timesfm-3.0-pytorch"
    context_length: int = Field(default=512, ge=16)
    horizon_hours: int = Field(default=24, ge=1)
    cache_ttl_hours: float = Field(default=8.0, ge=0.0)
    multivariate_covariates: list[str] = Field(default_factory=list)
    expectancy_gate: TimesFMExpectancyGateConfig | None = None
    volatility_trailing_adjustment: bool = True
    sizing_tail_risk_adjustment: bool = True
    stat_arb_confirmation: bool = True
    momentum_anti_exhaustion: bool = True
    allow_statistical_fallback: bool = False


class MT5Config(SubscriptableConfig):
    broker_utc_offset_hours: int = Field(default=3, ge=-12, le=14)
    timeframes: list[str] = Field(default_factory=lambda: ["M15", "H1", "H4", "D1", "W1"])


class TradingConfig(SubscriptableConfig):
    strategy_profile: str | None = Field(default="ai_only")
    decision_mode: Literal["ai_only", "hybrid", "quant_profile"] | None = Field(default="ai_only")
    allow_hedging: bool | None = Field(default=DEFAULT_ALLOW_HEDGING)
    cost_mode: str | None = "standard"
    stage1_self_consistency_enabled: bool | None = True
    caveman_mode: bool | None = True
    parallel_asset_analysis: bool | None = True
    parallel_max_concurrency: int | None = Field(default=2, ge=1, le=32)
    on_skill_load_failure: str | None = "abort"
    auto_execute: bool | None = False
    force_live_override: bool | None = False
    auto_execute_min_confluence: int | None = Field(default=DEFAULT_AUTO_EXECUTE_MIN_CONFLUENCE, ge=1, le=20)
    auto_execute_min_confidence: float | None = Field(default=DEFAULT_AUTO_EXECUTE_MIN_CONFIDENCE, ge=0.0, le=1.0)
    auto_execute_active_hours_utc_start: int | None = Field(default=6, ge=0, le=23)
    auto_execute_active_hours_utc_end: int | None = Field(default=22, ge=0, le=23)
    position_review_interval_hours: float | None = Field(default=4.0, ge=0.1, le=168.0)
    position_review: PositionReviewConfig | None = None
    min_reanalysis_minutes: int | None = Field(default=30, ge=1, le=1440)
    min_paper_trades_before_live: int | None = Field(default=50, ge=0, le=1000)
    min_paper_win_rate_pct: float | None = Field(default=55.0, ge=0.0, le=100.0)
    asset_universe: list[str] | None = None
    quant_universe: list[str] | None = None
    quant_universe_file: str | None = None
    symbols: list[str] | None = None
    lot_size: float | None = Field(default=None, ge=0.01, le=100.0)
    risk: RiskConfig | None = None
    paper_trading: PaperTradingConfig | None = None
    position_guardian: PositionGuardianConfig | None = None
    weekend_management: WeekendManagementConfig | None = None
    signal_arbitration: SignalArbitrationConfig | None = None
    edge_strategy: EdgeStrategyConfig | None = None
    schedule: TradingScheduleConfig | None = None
    trigger_checker: TriggerCheckerConfig | None = None
    trailing_stop: TrailingStopConfig | None = None
    timesfm: TimesFMConfig | None = None
    mt5: MT5Config | None = None
    indicators: IndicatorsConfig | None = None


class UIConfig(SubscriptableConfig):
    theme: str | None = Field(default="retro_vintage")
    steer_mode: str | None = Field(default="one-at-a-time")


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
    harness: HarnessConfig | None = None
    evals: EvalsConfig | None = None
    benchmark: BenchmarkConfig | None = None
    security: SecurityConfig | None = None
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
    claude: ClaudeConfig | None = None
    cost_tracking: CostTrackingConfig | dict[str, Any] | None = Field(default_factory=CostTrackingConfig)
    data_retention_days: int | DataRetentionDaysConfig | None = None
    backtest: BacktestConfig | None = None
    analysis: AnalysisConfig | None = None
    agent_architecture: AgentArchitectureConfig | None = None
    search: SearchConfig | None = None
    pattern_similarity: PatternSimilarityConfig | None = None
    scenario_tree: ScenarioTreeConfig | None = None
    context_compaction: ContextCompactionConfig | None = None
    progressive_tools: ProgressiveToolsConfig | None = None
    gepa_evolution: GepaEvolutionConfig | None = None
    verification_engine: VerificationEngineConfig | None = None
    alpha_discovery: AlphaDiscoveryConfig | None = None
    strategy_synthesis: StrategySynthesisConfig | None = None
    news_classification: NewsClassificationConfig | None = None
    workspace: WorkspaceConfig | None = None
    mcp: McpConfig | None = None

    @model_validator(mode="after")
    def validate_all_sections(self) -> TradingAgentConfig:
        if self.model_extra:
            import difflib

            known_roots = set(TradingAgentConfig.model_fields.keys()) | {"_config_version"}
            deprecated_roots = {"token_budget", "learning_loop"}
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
        return self
