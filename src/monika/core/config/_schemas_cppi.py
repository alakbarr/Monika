"""Strongly-typed Pydantic configuration schema for linear Decimal CPPI drawdown sizing governor."""

from __future__ import annotations

import math

from pydantic import BaseModel, ConfigDict, Field, model_validator


class CppiGovernorConfig(BaseModel):
    """Adaptive linear CPPI sizing governor configuration (strict extra='forbid')."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    enabled: bool = True
    dd_floor_pct: float = Field(default=14.0, ge=5.0, le=25.0)
    min_multiplier: float = Field(default=0.30, ge=0.10, le=1.0)
    max_boost_multiplier: float = Field(default=1.40, ge=1.0, le=1.60)
    friday_cap_all_day: bool = True
    friday_max_multiplier: float = Field(default=1.00, ge=0.30, le=1.00)
    stale_mtm_fallback_multiplier: float = Field(default=0.50, ge=0.10, le=1.00)

    def __getitem__(self, key: str) -> object:
        return getattr(self, key)

    def get(self, key: str, default: object = None) -> object:
        return getattr(self, key, default)

    def __contains__(self, key: object) -> bool:
        return isinstance(key, str) and hasattr(self, key)

    @model_validator(mode="after")
    def _validate_bounds(self) -> CppiGovernorConfig:
        vals = (
            self.dd_floor_pct,
            self.min_multiplier,
            self.max_boost_multiplier,
            self.friday_max_multiplier,
            self.stale_mtm_fallback_multiplier,
        )
        if not all(math.isfinite(v) for v in vals):
            raise ValueError("cppi_governor numeric fields must be finite")
        if self.min_multiplier > self.max_boost_multiplier:
            raise ValueError(
                f"cppi_governor.min_multiplier ({self.min_multiplier}) "
                f"must be <= max_boost_multiplier ({self.max_boost_multiplier})"
            )
        if self.friday_max_multiplier < self.min_multiplier:
            raise ValueError(
                f"cppi_governor.friday_max_multiplier ({self.friday_max_multiplier}) "
                f"must be >= min_multiplier ({self.min_multiplier})"
            )
        return self


class SelectiveVixShieldConfig(BaseModel):
    """Selective VIX/VIX3M term-structure backwardation shield configuration."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    enabled: bool = False
    mild_ratio: float = Field(default=1.02, ge=0.90, le=1.50)
    mild_mult: float = Field(default=0.75, ge=0.20, le=1.0)
    severe_ratio: float = Field(default=1.12, ge=1.0, le=2.0)
    severe_mult: float = Field(default=0.45, ge=0.10, le=1.0)
    max_trading_days_stale: int = Field(default=4, ge=1, le=10)
    stale_fallback_mult: float = Field(default=0.75, ge=0.25, le=1.0)
    shielded_strategies: list[str] = Field(
        default_factory=lambda: [
            "connors_rsi2_equity",
            "index_ibs_pullback",
            "equity_intraday_gap_fade",
        ]
    )

    def __getitem__(self, key: str) -> object:
        return getattr(self, key)

    def get(self, key: str, default: object = None) -> object:
        return getattr(self, key, default)

    def __contains__(self, key: object) -> bool:
        return isinstance(key, str) and hasattr(self, key)

    @model_validator(mode="after")
    def _validate_shield_bounds(self) -> SelectiveVixShieldConfig:
        vals = (self.mild_ratio, self.mild_mult, self.severe_ratio, self.severe_mult, self.stale_fallback_mult)
        if not all(math.isfinite(v) for v in vals):
            raise ValueError("selective_vix_shield numeric fields must be finite")
        if self.mild_ratio > self.severe_ratio:
            raise ValueError("selective_vix_shield.mild_ratio must be <= severe_ratio")
        if self.severe_mult > self.mild_mult:
            raise ValueError("selective_vix_shield.severe_mult must be <= mild_mult")
        return self


__all__ = ["CppiGovernorConfig", "SelectiveVixShieldConfig"]
