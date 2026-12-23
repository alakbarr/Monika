"""
Pydantic Schemas for strongly-typed configuration validation (H6, M-3, M-4, Wave 5 strict extra='forbid').
"""

from __future__ import annotations

import math
from typing import Any, Literal, Union

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, SecretStr, field_validator, model_validator

from monika.core.config._schemas_cppi import CppiGovernorConfig, SelectiveVixShieldConfig
from monika.core.config._strategy_profile_catalog import DEFAULT_AI_ENGINE
from monika.core.config.risk_defaults import (
    DEFAULT_AI_RISK_MULTIPLIER,
    DEFAULT_ALLOW_HEDGING,
    DEFAULT_AUTO_EXECUTE_MIN_CONFIDENCE,
    DEFAULT_AUTO_EXECUTE_MIN_CONFLUENCE,
    DEFAULT_MAX_DAILY_DRAWDOWN_PERCENT,
    DEFAULT_MAX_WEEKLY_DRAWDOWN_PERCENT,
    DEFAULT_MIN_RR_RATIO,
    DEFAULT_VIX_THRESHOLDS,
    coalesce_risk_alias_mapping,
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
    @property
    def max_risk_per_trade_percent(self) -> float | None:
        return self.risk_percent_per_trade

    @property
    def risk_per_trade_pct(self) -> float | None:
        return self.risk_percent_per_trade

    @property
    def max_risk_per_trade_pct(self) -> float | None:
        return self.risk_percent_per_trade

    @property
    def daily_drawdown_limit(self) -> float | None:
        return self.max_daily_drawdown_percent

    @model_validator(mode="before")
    @classmethod
    def _coalesce_risk_aliases(cls, data: Any) -> Any:
        return coalesce_risk_alias_mapping(data)

    risk_percent_per_trade: float | None = Field(
        default=1.0,
        ge=0.1,
        le=5.0,
        validation_alias=AliasChoices(
            "risk_percent_per_trade",
            "max_risk_per_trade_percent",
            "risk_per_trade_pct",
            "max_risk_per_trade_pct",
        ),
    )
    max_risk_amount_usd: float | None = Field(default=1000.0, ge=0.0)
    dynamic_risk_scaling: bool | None = True
    dynamic_risk_min_pct: float | None = Field(default=0.25, ge=0.05, le=5.0)
    dynamic_risk_max_pct: float | None = Field(default=1.0, ge=0.1, le=5.0)
    dynamic_risk_lookback_trades: int | None = Field(default=20, ge=1, le=500)
    max_daily_drawdown_percent: float | None = Field(
        default=DEFAULT_MAX_DAILY_DRAWDOWN_PERCENT,
        ge=0.5,
        le=15.0,
        validation_alias=AliasChoices("max_daily_drawdown_percent", "daily_drawdown_limit"),
    )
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
    max_concurrent_positions_per_cluster: int | None = Field(default=2, ge=1, le=20)
    us_equity_max_concurrent: int | None = Field(default=12, ge=0, le=30)
    metals_max_concurrent: int | None = Field(default=2, ge=1, le=6)
    metals_risk_multiplier: float | None = Field(default=1.5, ge=0.5, le=3.0)
    ai_risk_multiplier: float | None = Field(default=DEFAULT_AI_RISK_MULTIPLIER, ge=0.1, le=1.5)
    slot_decay_weights: list[float] | None = None
    max_portfolio_heat_pct: float | None = Field(default=4.0, ge=0.5, le=25.0)
    max_daily_new_entry_heat_pct: float | None = Field(default=6.5, ge=1.0, le=25.0)
    cppi_governor: CppiGovernorConfig | None = None
    three_track_isolation_enabled: bool = False
    selective_vix_shield: SelectiveVixShieldConfig | None = None
    max_usd_exposure: int | None = Field(default=None, ge=1, le=20)
    max_jpy_exposure: int | None = Field(default=None, ge=1, le=20)
    max_daily_trades: int | None = Field(default=10, ge=1, le=100)
    correlation_limit: int | None = Field(default=3, ge=1, le=50)
    news_window_minutes: int | None = Field(default=15, ge=0, le=240)
    post_loss_cooldown_minutes: int | None = Field(default=120, ge=0, le=1440)
    post_sl_cooldown_hours: float | None = Field(default=2.0, ge=0.0, le=72.0)
    consecutive_loss_pause_threshold: int | None = Field(default=3, ge=1, le=20)
    max_consecutive_losses_per_symbol: int | None = Field(default=3, ge=1, le=20)
    suspension_hours_after_consecutive_losses: int | None = Field(default=12, ge=1, le=168)
    min_rr_ratio: float | None = Field(default=DEFAULT_MIN_RR_RATIO, ge=0.5, le=10.0)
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
    index_ibs_max_concurrent: int | None = Field(default=None, ge=0, le=10)
    crypto_max_concurrent: int | None = Field(default=None, ge=0, le=10)
    ai_council_max_concurrent: int | None = Field(default=None, ge=1, le=14)
    ai_council_risk_percent_per_trade: float | None = Field(default=None, ge=0.1, le=2.0)
    ai_council_use_judge_tier_sizing: bool | None = None
    quant_max_concurrent: int | None = Field(default=None, ge=1, le=100)
    quant_daily_new_entry_heat_pct: float | None = Field(default=None, ge=0.5, le=50.0)
    ai_daily_new_entry_heat_pct: float | None = Field(default=None, ge=0.25, le=50.0)
    quant_max_daily_trades: int | None = Field(default=None, ge=1, le=200)
    ai_max_daily_trades: int | None = Field(default=None, ge=1, le=200)
    max_single_trade_risk_pct: float | None = Field(default=None, ge=0.25, le=5.0)
    strategy_min_rr_overrides: dict[str, float] | None = None
    max_spread_to_tp_ratio: float | None = Field(default=None, gt=0.0, le=0.25)
    group_position_limits: dict[str, int] | None = None
    index_overlap_policy: Literal["quant_priority_exclusive", "symbol_exclusive", "slot_scoped"] | None = None
    sleeve_vol_parity_multipliers: dict[str, float] | None = None
    group_slot_decay_weights: dict[str, list[float]] | None = None
    rollover_protection_enabled: bool = True
    max_open_gap_atr: float | None = Field(default=None, ge=0.0)
    allow_synthetic_atr_fallback: bool = False
    minimum_sl_pips: float = Field(default=5.0, ge=0.0)
    max_slippage_pips: float = Field(default=3.0, ge=0.0)

    @model_validator(mode="after")
    def validate_council_risk_overrides(self) -> RiskConfig:
        if self.strategy_min_rr_overrides is not None:
            from monika.core.risk.ev_rr_policy import (
                EV_RR_ALLOWED_STRATEGIES,
                MAX_SCOPED_RR_CEILING,
                MIN_SCOPED_RR_FLOOR,
                to_positive_decimal,
            )

            for raw_sid, raw_val in self.strategy_min_rr_overrides.items():
                sid = str(raw_sid or "").strip().lower()
                if sid not in EV_RR_ALLOWED_STRATEGIES:
                    raise ValueError(
                        f"strategy_min_rr_overrides key '{raw_sid}' is not in EV-positive whitelist "
                        f"{sorted(EV_RR_ALLOWED_STRATEGIES)}"
                    )
                dec_val = to_positive_decimal(raw_val)
                if dec_val is None or dec_val < MIN_SCOPED_RR_FLOOR or dec_val > MAX_SCOPED_RR_CEILING:
                    raise ValueError(
                        f"strategy_min_rr_overrides['{sid}'] must be in "
                        f"[{MIN_SCOPED_RR_FLOOR}, {MAX_SCOPED_RR_CEILING}], got {raw_val!r}"
                    )
        if self.group_position_limits is not None:
            for grp, cap in self.group_position_limits.items():
                if cap < 0 or cap > 50:
                    raise ValueError(f"group_position_limits['{grp}'] must be int in [0, 50], got {cap!r}")
        if self.sleeve_vol_parity_multipliers is not None:
            for sid, mult in self.sleeve_vol_parity_multipliers.items():
                if not math.isfinite(mult) or mult < 0.1 or mult > 3.0:
                    raise ValueError(
                        f"sleeve_vol_parity_multipliers['{sid}'] must be finite in [0.1, 3.0], got {mult!r}"
                    )
        if self.group_slot_decay_weights is not None:
            for grp, w_list in self.group_slot_decay_weights.items():
                if not w_list or any(not math.isfinite(w) or w <= 0.0 or w > 1.0 for w in w_list):
                    raise ValueError(f"group_slot_decay_weights['{grp}'] must contain non-empty weights in (0.0, 1.0]")
        if (
            self.quant_max_concurrent is not None
            and self.ai_council_max_concurrent is not None
            and self.max_concurrent_positions is not None
            and (self.quant_max_concurrent + self.ai_council_max_concurrent) > self.max_concurrent_positions
        ):
            raise ValueError("quant_max_concurrent + ai_council_max_concurrent must be <= max_concurrent_positions")
        if (
            self.quant_daily_new_entry_heat_pct is not None
            and self.ai_daily_new_entry_heat_pct is not None
            and self.max_daily_new_entry_heat_pct is not None
            and (self.quant_daily_new_entry_heat_pct + self.ai_daily_new_entry_heat_pct)
            > (self.max_daily_new_entry_heat_pct + 1e-9)
        ):
            raise ValueError(
                "quant_daily_new_entry_heat_pct + ai_daily_new_entry_heat_pct must be <= max_daily_new_entry_heat_pct"
            )
        if (
            self.quant_max_daily_trades is not None
            and self.ai_max_daily_trades is not None
            and self.max_daily_trades is not None
            and (self.quant_max_daily_trades + self.ai_max_daily_trades) > self.max_daily_trades
        ):
            raise ValueError("quant_max_daily_trades + ai_max_daily_trades must be <= max_daily_trades")
        return self

    @field_validator("group_position_limits", mode="before")
    @classmethod
    def _reject_bool_group_position_limits(cls, val: Any) -> Any:
        if isinstance(val, dict):
            for grp, cap in val.items():
                if isinstance(cap, bool):
                    raise ValueError(f"group_position_limits['{grp}'] cannot be bool (got {cap!r})")
        return val


class PaperTradingConfig(SubscriptableConfig):
    enabled: bool | None = True
    initial_balance: float | None = Field(default=10000.0, ge=1.0)
    streak_loss_policy: str | None = Field(default="warn_and_scale", pattern="^(warn_and_scale|disabled|strict|block)$")
    pause_system_on_daily_sl_limit: bool | None = False
    streak_risk_scale_factor: float | None = Field(default=0.5, ge=0.1, le=1.0)
    suspension_hours: int | None = Field(default=12, ge=1, le=168)
    tp_detection_method: str | None = Field(default="close_price")
    realistic_sl_tp_conflict: str | None = Field(default="sl_wins")
    max_paper_trade_holding_hours: float | None = Field(default=24.0, ge=1.0)
    spread_realistic_multiplier: float | None = Field(default=2.0, ge=0.0)
    spread_multipliers: dict[str, float] | None = None
    min_trades_for_live: int | None = Field(default=50, ge=0)
    min_win_rate_for_live: float | None = Field(default=0.55, ge=0.0, le=1.0)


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
    confidence_threshold: float | None = Field(default=None, ge=0.0, le=1.0)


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


class DecisionEnsembleConfig(SubscriptableConfig):
    """Configuration for Asymmetric Brier-Weighted Decision Ensemble v3."""

    enabled: bool = True
    mode: Literal["selective_uncertainty", "always_on"] = "selective_uncertainty"
    uncertainty_band_low: float = Field(default=0.10, ge=0.0, le=0.5)
    uncertainty_band_high: float = Field(default=0.90, ge=0.5, le=1.0)
    secondary_model: str = "opencode/jev-1.13-free"
    primary_weight: float = Field(default=0.75, ge=0.0, le=1.0)
    secondary_weight: float = Field(default=0.25, ge=0.0, le=1.0)
    smoothing_alpha: float = Field(default=0.05, ge=0.0, le=0.5)
    secondary_timeout_seconds: float = Field(default=1.2, ge=0.1, le=30.0)
    jsd_escalation_threshold: float = Field(default=0.12, ge=0.0, le=1.0)
    payload_qps_pacing_seconds: float = Field(default=1.5, ge=0.0, le=30.0)
    multi_key_payload_qps_pacing_seconds: float = Field(default=0.25, ge=0.0, le=30.0)
    multi_key_pacing_min_keys: int = Field(default=4, ge=1, le=100)
    primary_positive_threshold: float = Field(default=0.58, ge=0.0, le=1.0)
    secondary_positive_threshold: float = Field(default=0.65, ge=0.0, le=1.0)
    fused_positive_threshold: float = Field(default=0.55, ge=0.0, le=1.0)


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
    daily_anthropic_limit: int = Field(
        default=0,
        ge=0,
        description="Optional paid-only daily Anthropic token warning cap (0 = disabled)",
    )
    daily_gemini_limit: int = Field(
        default=0,
        ge=0,
        description="Optional paid-only daily Gemini token warning cap (0 = disabled; free-tier quotas use GeminiRateLimiter)",
    )
    daily_token_limit: int = Field(
        default=0,
        ge=0,
        description="Optional legacy daily token cap alias (0 = disabled)",
    )
    trading: CostBucketConfig | None = None
    quant_audit: CostBucketConfig | None = None
    quant_audit_daily_budget_usd: float = Field(default=0.60, ge=0.0)
    general: CostBucketConfig | None = None
    autonomous: CostBucketConfig | None = None


class DiscoverySettingsConfig(SubscriptableConfig):
    """Settings v5 runtime control knobs for UDMC catalog discovery scheduler."""

    enabled: bool = True
    auto_sync_interval_hours: int = Field(default=12, ge=1, le=720)
    sync_on_startup: bool = True


class LLMConfig(SubscriptableConfig):
    default_model: str | None = None
    default_provider: str | None = None
    embedding_model: str | None = None
    active_profile: str | None = None
    daily_token_budget: int | None = Field(default=None, ge=0)
    task_roles: dict[str, TaskRoleConfig] | None = None
    discovery: DiscoverySettingsConfig | None = Field(default_factory=DiscoverySettingsConfig)
    credential_pool: dict[str, Any] | None = None
    per_turn_timeout_seconds: float | None = Field(default=360.0, ge=5.0, le=900.0)
    chat_sticky_model: bool | None = Field(
        default=True, description="Keep model affinity consistent across chat turns to maximize KV cache reuse"
    )
    small_roles_anchor: SmallRolesAnchorConfig | None = Field(default_factory=SmallRolesAnchorConfig)
    cache_warming: CacheWarmingConfig | None = Field(default_factory=CacheWarmingConfig)
    cycle_budget: CycleBudgetConfig | None = Field(default_factory=CycleBudgetConfig)
    decision_ensemble: DecisionEnsembleConfig | None = Field(default_factory=DecisionEnsembleConfig)

    @model_validator(mode="after")
    def _validate_antigravity_profiles_and_policies(self) -> LLMConfig:
        from monika.core.config.antigravity_spec import validate_antigravity_role_policies

        validate_antigravity_role_policies(self.model_dump())
        return self


class SchedulerConfig(SubscriptableConfig):
    cycle_interval_hours: float | None = Field(default=8.0, ge=0.1, le=72.0)
    brief_reuse_hours: float = Field(default=2.0, ge=0.25, le=24.0)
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
    adapter_type: str | None = "live"
    remote_gateway_url: str | None = "http://127.0.0.1:8080"
    remote_gateway_token: SecretStr | None = None
    mt5_common_dir: str | None = ""
    auto_sync_ea: bool = True
    auto_restart_mt5_on_ea_update: bool = True
    max_spread_multiplier: dict[str, Any] | None = None
    force_live_override: bool | None = False
    expected_trade_mode: str | None = None
    max_trigger_slippage_pct: float | None = Field(default=0.5, ge=0.0, le=100.0)
    max_trigger_slippage_pips: float | None = Field(default=None, ge=0.0)
    magic_number: int | None = None
    tranche_scaling: dict[str, Any] | None = None
    rate_limiter: dict[str, Any] | None = None
    reconciliation: dict[str, Any] | None = None
    reconciliation_interval_seconds: int | None = Field(default=60, ge=1)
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
    decision_prescreen_enabled: bool = True


class PositionGuardianConfig(SubscriptableConfig):
    enabled: bool = True
    strategy: str = "close_before_news"
    check_interval_seconds: int = Field(default=300, ge=1, le=86400)
    warning_minutes: int = Field(default=30, ge=0, le=1440)
    impact_levels: list[str] = Field(default_factory=lambda: ["high"])


class WeekendManagementConfig(SubscriptableConfig):
    enabled: bool = True
    strategy: str = "close_if_profitable"
    gap_protection_hours: int = Field(default=2, ge=0, le=48)
    exempted_symbols: list[str] = Field(default_factory=lambda: ["BTCUSD"])
    profit_threshold_pct: float = Field(default=0.5, ge=0.0, le=100.0)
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
    max_hold_minutes: int = Field(default=60, ge=1)


class EdgeTsmMomentumConfig(SubscriptableConfig):
    enabled: bool = True
    lookbacks_days: list[int] = Field(default_factory=lambda: [63, 126, 252])
    lookback_short: int | None = Field(default=None, ge=1)
    lookback_med: int | None = Field(default=None, ge=1)
    lookback_long: int | None = Field(default=None, ge=1)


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
    required: bool = False
    profile_lookback_bars: int = Field(default=30, ge=1)
    value_area_pct: float = Field(default=0.7, gt=0.0, le=1.0)


class EdgeVolatilityRegimeConfig(SubscriptableConfig):
    enabled: bool = True
    chop_atr_percentile_max: int = Field(default=25, ge=0, le=100)
    lookback_bars: int = Field(default=20, ge=1)


class EdgeStrategyConfig(SubscriptableConfig):
    signal_cooldown_seconds: int = Field(default=3600, ge=0)
    macro_gate_exempt_strategies: list[str] = Field(default_factory=lambda: ["gap_fade"])
    min_adx_for_trend: float = Field(default=20.0, ge=0.0, le=100.0)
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
    custom_strategy_ids: list[str] = Field(default_factory=list)
    custom_profile_certification_hmac: str | None = None


class TradingScheduleConfig(SubscriptableConfig):
    weekend_btc_only_mode: bool = True
    min_reanalysis_minutes: int = Field(default=30, ge=1)
    analysis_cycle_hours: float = Field(default=8.0, ge=0.1)
    trigger_check_minutes: int = Field(default=2, ge=1)
    news_check_minutes: int = Field(default=5, ge=1)
    macro_data_refresh_minutes: float = Field(default=30.0, gt=0.0)
    macro_data_fetch_timeout_seconds: float = Field(default=120.0, gt=0.0)
    market_data_sync_interval_seconds: int = Field(default=180, ge=5)
    scraper_stagger_seconds: int = Field(default=10, ge=0)
    max_news_reruns_per_day: int = Field(default=8, ge=0)
    warmup_timeout_seconds: int = Field(default=360, ge=1)
    timezone: str = "Asia/Jakarta"
    cycle_times_local: list[str] = Field(default_factory=list)
    global_brief_times_local: list[str] = Field(default_factory=lambda: ["07:00", "15:00", "20:00"])
    session_trigger_enabled: bool = False
    daily_report_time_local: str = "08:00"
    weekly_report_weekday: int = Field(default=5, ge=0, le=6)
    run_immediately_on_first_start: bool = False
    catch_up_missed_cycles: bool = True
    catch_up_overdue_multiplier: float = Field(default=1.5, gt=0.0)
    cron_expression: str | None = None
    tick_stream_interval_seconds: float = Field(default=5.0, ge=0.5)
    tick_poller_interval_seconds: float = Field(default=0.25, ge=0.05)
    global_brief_always_enabled: bool = False
    brief_reuse_hours: float = Field(default=2.0, ge=0.25, le=24.0)
    news_watcher_state_file: str | None = None


class TriggerCheckerConfig(SubscriptableConfig):
    max_trigger_age_hours: float = Field(default=18.0, ge=0.1)
    auto_close_on_invalidation: bool = False


class TrailingStopConfig(SubscriptableConfig):
    enabled: bool = True
    sleeve_exit_engine_enabled: bool = True
    breakeven_atr_multiple: float = Field(default=1.8, ge=0.0)
    trail_atr_multiple: float = Field(default=1.8, ge=0.0)
    trailing_activation_atr_multiple: float | None = Field(default=None, gt=0.0)
    spread_buffer_atr: float = Field(default=0.1, ge=0.0)
    min_trail_step_atr: float = Field(default=0.1, ge=0.0)
    timeframe: str = "H1"
    check_interval_minutes: int = Field(default=5, ge=1)
    partial_tp_enabled: bool = True
    partial_tp1_fraction: float = Field(default=0.60, gt=0.0, lt=1.0)
    partial_tp1_atr_multiple: float = Field(default=1.00, gt=0.0, le=10.0)
    partial_tp1_be_buffer_atr: float = Field(default=0.05, ge=0.0, le=2.0)
    runner_tp2_atr_multiple: float = Field(default=2.25, gt=0.5, le=20.0)

    @model_validator(mode="after")
    def _validate_partial_tp_geometry(self) -> TrailingStopConfig:
        if self.runner_tp2_atr_multiple <= self.partial_tp1_atr_multiple:
            raise ValueError("runner_tp2_atr_multiple must be strictly greater than partial_tp1_atr_multiple")
        return self


class ScannerConfig(SubscriptableConfig):
    enabled: bool = True
    profile: Literal["dual_tf_core", "all_4_multitf"] = "dual_tf_core"
    universe_mode: Literal["mt5_liquid", "watchlist_only"] = "mt5_liquid"
    max_spread_atr_ratio: float = Field(default=0.12, gt=0.0, le=0.50)
    triage_enabled: bool = True
    max_llm_candidates: int = Field(default=8, ge=1, le=25)
    min_llm_candidates: int = Field(default=1, ge=1, le=15)
    include_equities: bool = False

    @model_validator(mode="after")
    def _validate_candidate_bounds(self) -> ScannerConfig:
        if self.max_llm_candidates < self.min_llm_candidates:
            raise ValueError("max_llm_candidates must be >= min_llm_candidates")
        return self


from monika.core.config._schemas_timesfm import (
    TimesFMConfig as TimesFMConfig,
    TimesFMConformalConfig as TimesFMConformalConfig,
    TimesFMDynamicExitConfig as TimesFMDynamicExitConfig,
    TimesFMExpectancyGateConfig as TimesFMExpectancyGateConfig,
    TimesFMMeanReversionGateConfig as TimesFMMeanReversionGateConfig,
    TimesFMScheduleProfileConfig as TimesFMScheduleProfileConfig,
    TimesFMSizingConfig as TimesFMSizingConfig,
    TimesFMVolShockConfig as TimesFMVolShockConfig,
)


class MT5Config(SubscriptableConfig):
    broker_utc_offset_hours: int = Field(default=3, ge=-12, le=14)
    timeframes: list[str] = Field(default_factory=lambda: ["M15", "H1", "H4", "D1", "W1"])
    process_isolation: bool = True
    critical_preempt_grace_seconds: float = Field(default=0.5, ge=0.05, le=5.0)
    incremental_ohlcv_sync: bool = True
    w1_cold_start_bars: int = Field(default=150, ge=20, le=500)
    incremental_min_bars: int = Field(default=5, ge=2, le=50)
    incremental_overlap_bars: int = Field(default=4, ge=1, le=20)
    deviation: int = Field(default=50, ge=5, le=200)
    magic: int | None = None
    magic_number: int | None = None
    path: str | None = None
    login: int | None = None


class TradingConfig(SubscriptableConfig):
    strategy_profile: str | None = Field(default="penta_multi_asset")
    previous_strategy_profile: str | None = Field(default=None)
    decision_mode: Literal["ai_only", "hybrid", "quant_profile"] | None = Field(default="hybrid")
    previous_decision_mode: Literal["ai_only", "hybrid", "quant_profile"] | None = Field(default=None)
    macro_conditional_rebuttal_enabled: bool = True
    specialist_decision_pretriage_enabled: bool = True
    ai_engine: Literal["classic_confluence", "macro_regime_council"] | None = Field(default=DEFAULT_AI_ENGINE)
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
    restricted_assets: list[str] | None = None
    quant_universe: list[str] | None = None
    quant_universe_file: str | None = None
    symbols: list[str] | None = None
    always_open_assets: list[str] | None = Field(default=None, alias="24_7_assets")
    dry_run: bool | None = False
    default_leverage: float | None = Field(default=100.0, gt=0.0)
    position_guardian_interval_seconds: int | None = Field(default=60, ge=1)
    inline_bull_desk_swarm: bool | None = True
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
    scanner: ScannerConfig | None = None
    timesfm: TimesFMConfig | None = None
    mt5: MT5Config | None = None
    indicators: IndicatorsConfig | None = None
