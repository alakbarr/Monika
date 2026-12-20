"""TimesFM 3.0 Pydantic configuration sub-schemas (extracted from _schemas_trading.py)."""

from __future__ import annotations

import math
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class _TimesFMSubConfig(BaseModel):
    """Strict dictionary-subscriptable base matching SubscriptableConfig."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    def __getitem__(self, key: str) -> object:
        return getattr(self, key)

    def get(self, key: str, default: object = None) -> object:
        return getattr(self, key, default)

    def __contains__(self, key: object) -> bool:
        return isinstance(key, str) and hasattr(self, key)


class TimesFMExpectancyGateConfig(_TimesFMSubConfig):
    enabled: bool = True
    default_horizon_steps: int = Field(default=6, ge=1)
    noise_cone_buffer_ratio: float = Field(default=0.2, ge=0.0, le=1.0)
    swing_exempt_strategies: list[str] | None = None


class TimesFMScheduleProfileConfig(_TimesFMSubConfig):
    timeframe: Literal["H1", "H4", "D1"]
    horizon_steps: int = Field(ge=1, le=168)
    context_length: int = Field(default=256, ge=32, le=4096)
    cache_ttl_hours: float = Field(default=4.0, ge=0.25)


class TimesFMConformalConfig(_TimesFMSubConfig):
    enabled: bool = True
    asymmetric_split_tail: bool = True
    alpha_lo: float = Field(default=0.10, ge=0.02, le=0.30)
    alpha_hi: float = Field(default=0.10, ge=0.02, le=0.30)
    aci_gamma: float = Field(default=0.05, ge=0.0, le=0.25)
    min_scale: float = Field(default=0.65, ge=0.3, le=1.0)
    max_scale: float = Field(default=1.75, ge=1.0, le=3.0)
    hedge_eta: float = Field(default=0.012, ge=0.001, le=0.2)
    use_student_t6: bool = True
    residual_check_min_samples: int = Field(default=15, ge=15, le=200)


class TimesFMMeanReversionGateConfig(_TimesFMSubConfig):
    enabled: bool = True
    on_demand_batch: bool = True
    use_3frame_market_neutral: bool = True
    benchmark_symbol: str = "US500"
    beta_window_bars: int = Field(default=60, ge=10, le=250)
    applicable_strategies: list[str] = Field(
        default_factory=lambda: ["connors_rsi2_equity", "equity_intraday_gap_fade"]
    )
    causal_expanding_wf: bool = True
    warmup_min_signals: int = Field(default=20, ge=5, le=200)
    drop_quantile: float = Field(default=0.22, ge=0.0, le=0.50)
    per_strategy_drop_quantile: dict[str, float] | None = Field(
        default_factory=lambda: {"connors_rsi2_equity": 0.0, "equity_intraday_gap_fade": 0.22}
    )
    max_d1_drift_atr: float = Field(default=0.25, ge=-1.0, le=2.0)
    crash_max_down_tail_to_sl: float = Field(default=1.85, ge=0.5, le=5.0)
    crash_max_vol_ratio: float = Field(default=1.90, ge=1.0, le=5.0)
    warmup_min_down_tail_to_sl: float = Field(default=0.65, ge=0.0, le=2.0)
    warmup_max_d1_drift_atr: float = Field(default=0.20, ge=-1.0, le=2.0)
    slot_rerank_blend_weight: float = Field(default=0.50, ge=0.0, le=1.0)
    include_live_open_quote: bool = True
    fail_closed_on_unavailable: bool = False

    @field_validator("per_strategy_drop_quantile")
    @classmethod
    def _validate_per_strategy_drop_quantile(cls, v: dict[str, float] | None) -> dict[str, float] | None:
        if v is None:
            return None
        for sid, q in v.items():
            if not math.isfinite(q) or not (0.0 <= q <= 0.50):
                raise ValueError(f"per_strategy_drop_quantile['{sid}'] must be in [0.0, 0.50], got {q!r}")
        return v


class TimesFMStrategySizingRuleConfig(_TimesFMSubConfig):
    mode: Literal[
        "equity_mr_crash_only",
        "index_ibs_tiered",
        "gap_fade_3frame",
        "metals_vol_gate",
        "neutral",
        "crypto_drift_guard",
    ] = "neutral"
    min_mult: float = Field(default=0.50, ge=0.0, le=1.0)
    max_mult: float = Field(default=1.25, ge=1.0, le=1.35)
    chop_vr_max: float = Field(default=0.85, ge=0.2, le=2.0)
    expand_vr_min: float = Field(default=1.05, ge=0.5, le=3.0)
    blowoff_vr_max: float = Field(default=1.85, ge=1.0, le=5.0)
    miscov_mult: float = Field(default=0.85, ge=0.2, le=1.0)
    parabolic_drift_max: float = Field(default=0.60, ge=0.0, le=5.0)


class TimesFMSizingConfig(_TimesFMSubConfig):
    enabled: bool = True
    allow_bounded_boost: bool = True
    smooth_sigmoid: bool = True
    min_multiplier: float = Field(default=0.65, ge=0.25, le=1.0)
    max_multiplier: float = Field(default=1.25, ge=1.0, le=1.35)
    defensive_only_strategies: list[str] = Field(default_factory=lambda: ["index_ibs_pullback"])
    extreme_vol_ratio_threshold: float = Field(default=1.80, ge=1.2, le=5.0)
    extreme_vol_multiplier: float = Field(default=0.70, ge=0.25, le=1.0)
    hard_single_trade_cap_pct: float = Field(default=3.50, gt=0.0, le=5.0)
    strategy_profiles: dict[str, TimesFMStrategySizingRuleConfig] | None = None


class TimesFMDynamicExitConfig(_TimesFMSubConfig):
    enabled: bool = True
    applicable_strategies: list[str] = Field(default_factory=lambda: ["connors_rsi2_equity"])
    profit_arm_r: float = Field(default=0.25, ge=0.05, le=2.0)
    low_vol_ratio_threshold: float = Field(default=0.90, ge=0.4, le=1.2)
    low_excursion_ratio_threshold: float = Field(default=0.90, ge=0.3, le=2.0)
    partial_close_fraction: float = Field(default=0.50, gt=0.0, lt=1.0)


class TimesFMVolShockConfig(_TimesFMSubConfig):
    enabled: bool = True
    shadow_only: bool = False
    benchmark_symbols: list[str] = Field(default_factory=lambda: ["US500", "US100", "XAUUSD", "BTCUSD"])
    median_vol_ratio_threshold: float = Field(default=1.15, ge=0.9, le=3.0)
    max_vol_ratio_threshold: float = Field(default=1.35, ge=1.0, le=4.0)
    heat_throttle_multiplier: float = Field(default=0.75, ge=0.3, le=1.0)


class TimesFMConfig(_TimesFMSubConfig):
    enabled: bool = True
    mode: str = "sidecar"
    autospawn: bool = True
    sidecar_url: str = "http://127.0.0.1:8002"
    sidecar_timeout: float = Field(default=15.0, gt=0.0)
    device: str = "cpu"
    model_id: str = "google/timesfm-3.0-pytorch"
    context_length: int = Field(default=512, ge=16)
    horizon_hours: int = Field(default=24, ge=1)
    cache_ttl_hours: float = Field(default=8.0, ge=0.0)
    representation: Literal["sota_hedge_pool", "stationary_dual_head", "log_price_nodetrend", "raw_legacy"] = (
        "sota_hedge_pool"
    )
    use_linear_detrending: bool = False
    use_batch_endpoint: bool = True
    multivariate_covariates: list[str] = Field(default_factory=list)
    macro_covariate_sources: list[str] = Field(default_factory=lambda: ["DXY", "VIX", "US10Y"])
    cross_asset_vol_covariates: bool = True
    council_representatives_sync: bool = True
    schedule_profiles: list[TimesFMScheduleProfileConfig] = Field(
        default_factory=lambda: [
            TimesFMScheduleProfileConfig(timeframe="H1", horizon_steps=24, context_length=256, cache_ttl_hours=3.5),
            TimesFMScheduleProfileConfig(timeframe="H4", horizon_steps=48, context_length=160, cache_ttl_hours=8.0),
            TimesFMScheduleProfileConfig(timeframe="D1", horizon_steps=8, context_length=128, cache_ttl_hours=18.0),
        ]
    )
    expectancy_gate: TimesFMExpectancyGateConfig | None = None
    conformal: TimesFMConformalConfig | None = None
    mean_reversion_gate: TimesFMMeanReversionGateConfig | None = None
    sizing: TimesFMSizingConfig | None = None
    dynamic_exit: TimesFMDynamicExitConfig | None = None
    vol_shock: TimesFMVolShockConfig | None = None
    volatility_trailing_adjustment: bool = True
    allow_statistical_fallback: bool = False


__all__ = [
    "TimesFMConfig",
    "TimesFMConformalConfig",
    "TimesFMDynamicExitConfig",
    "TimesFMExpectancyGateConfig",
    "TimesFMMeanReversionGateConfig",
    "TimesFMScheduleProfileConfig",
    "TimesFMSizingConfig",
    "TimesFMStrategySizingRuleConfig",
    "TimesFMVolShockConfig",
]
