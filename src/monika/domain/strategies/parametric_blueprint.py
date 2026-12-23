"""Typed Parametric Factor-DSL Blueprint (ZERO eval/exec, strict extra='forbid').

Connects declarative LLM/Quant strategy hypotheses directly to Monika's Alpha Zoo 272
``FactorRegistry`` using strictly causal ``zscore_60`` / ``pctile_120`` normalization.
"""

from __future__ import annotations

import hashlib
import math
from typing import Any, Literal

import numpy as np
import pandas as pd
from pydantic import BaseModel, ConfigDict, Field, model_validator

UMRE_REGIME_VALUES: tuple[str, ...] = (
    "TREND_BULL",
    "TREND_BEAR",
    "RANGE_NEUTRAL",
    "VOL_COMPRESSION",
    "VOL_SHOCK",
    "CRISIS_LIQUIDATION",
)

UmreRegimeLiteral = Literal[
    "TREND_BULL",
    "TREND_BEAR",
    "RANGE_NEUTRAL",
    "VOL_COMPRESSION",
    "VOL_SHOCK",
    "CRISIS_LIQUIDATION",
]


class FactorRule(BaseModel):
    """Single declarative causal factor condition over a normalized Alpha Zoo series."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    factor_name: str = Field(min_length=2, max_length=64)
    transform: Literal["zscore_60", "pctile_120"]
    operator: Literal[">", ">=", "<", "<="]
    threshold: float

    @model_validator(mode="after")
    def _validate_threshold_bounds(self) -> FactorRule:
        if not math.isfinite(self.threshold):
            raise ValueError("threshold must be finite")
        if self.transform == "zscore_60" and not (-3.0 <= self.threshold <= 3.0):
            raise ValueError(f"zscore_60 threshold {self.threshold} outside [-3.0, 3.0]")
        if self.transform == "pctile_120" and not (5.0 <= self.threshold <= 95.0):
            raise ValueError(f"pctile_120 threshold {self.threshold} outside [5.0, 95.0]")
        return self


class ParametricStrategyBlueprint(BaseModel):
    """Hypothesis-first, multi-asset declarative strategy blueprint with hard R:R and regime invariants."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    economic_mechanism: str = Field(min_length=40, max_length=1200)
    orthogonality_justification: str = Field(min_length=30, max_length=900)
    falsification_criteria: str = Field(min_length=25, max_length=900)
    target_regimes: tuple[UmreRegimeLiteral, ...] = Field(min_length=1, max_length=3)
    toxic_regimes: tuple[UmreRegimeLiteral, ...] = Field(min_length=1, max_length=4)

    strategy_id: str = Field(pattern=r"^[a-z0-9_]{4,64}$")
    family: Literal["sat_trend", "sat_mr", "sat_squeeze", "sat_range", "sat_crisis_short", "sat_crisis_hedge"]
    asset_basket: tuple[str, ...] = Field(min_length=2, max_length=12)
    timeframe: Literal["H4", "D1"]
    direction_mode: Literal["LONG_ONLY", "SHORT_ONLY", "TWO_SIDED"]
    payoff_profile: Literal["HIGH_WR_MR", "HIGH_SKEW_TREND"]
    crisis_hedge: bool = False
    entry_rules: tuple[FactorRule, ...] = Field(min_length=2, max_length=4)
    sl_atr_mult: float = Field(ge=1.0, le=3.5)
    tp_atr_mult: float = Field(ge=1.8, le=9.0)
    exit_style: Literal["ai_r_ratchet", "d1_atr_trail", "metals_ema20_trail", "equity_sma5_d1"]
    max_hold_bars: int = Field(ge=3, le=45)
    max_friction_sl_ratio: float = Field(default=0.25, gt=0.0, le=0.25)

    @model_validator(mode="after")
    def _validate_quant_invariants(self) -> ParametricStrategyBlueprint:
        if (self.tp_atr_mult / self.sl_atr_mult) < 1.50:
            raise ValueError(f"R:R invariant violated: {self.tp_atr_mult}/{self.sl_atr_mult} < 1.50")
        overlap = set(self.target_regimes) & set(self.toxic_regimes)
        if overlap:
            raise ValueError(f"target_regimes and toxic_regimes overlap: {sorted(overlap)}")
        fnames = [r.factor_name for r in self.entry_rules]
        if len(set(fnames)) < len(fnames):
            raise ValueError("Duplicate factor_name inside entry_rules")
        return self

    def blueprint_hash(self) -> str:
        """Return deterministic 16-char SHA-256 content digest."""
        return hashlib.sha256(self.model_dump_json().encode("utf-8")).hexdigest()[:16]


BLUEPRINT_RESPONSE_SCHEMA: dict[str, Any] = {
    "type": "OBJECT",
    "properties": {
        "economic_mechanism": {"type": "STRING"},
        "orthogonality_justification": {"type": "STRING"},
        "falsification_criteria": {"type": "STRING"},
        "target_regimes": {"type": "ARRAY", "items": {"type": "STRING", "enum": list(UMRE_REGIME_VALUES)}},
        "toxic_regimes": {"type": "ARRAY", "items": {"type": "STRING", "enum": list(UMRE_REGIME_VALUES)}},
        "strategy_id": {"type": "STRING"},
        "family": {
            "type": "STRING",
            "enum": ["sat_trend", "sat_mr", "sat_squeeze", "sat_range", "sat_crisis_short", "sat_crisis_hedge"],
        },
        "asset_basket": {"type": "ARRAY", "items": {"type": "STRING"}},
        "timeframe": {"type": "STRING", "enum": ["H4", "D1"]},
        "direction_mode": {"type": "STRING", "enum": ["LONG_ONLY", "SHORT_ONLY", "TWO_SIDED"]},
        "payoff_profile": {"type": "STRING", "enum": ["HIGH_WR_MR", "HIGH_SKEW_TREND"]},
        "crisis_hedge": {"type": "BOOLEAN"},
        "entry_rules": {
            "type": "ARRAY",
            "items": {
                "type": "OBJECT",
                "properties": {
                    "factor_name": {"type": "STRING"},
                    "transform": {"type": "STRING", "enum": ["zscore_60", "pctile_120"]},
                    "operator": {"type": "STRING", "enum": [">", ">=", "<", "<="]},
                    "threshold": {"type": "NUMBER"},
                },
                "required": ["factor_name", "transform", "operator", "threshold"],
            },
        },
        "sl_atr_mult": {"type": "NUMBER", "minimum": 1.0, "maximum": 3.5},
        "tp_atr_mult": {"type": "NUMBER", "minimum": 1.8, "maximum": 9.0},
        "exit_style": {
            "type": "STRING",
            "enum": ["ai_r_ratchet", "d1_atr_trail", "metals_ema20_trail", "equity_sma5_d1"],
        },
        "max_hold_bars": {"type": "INTEGER", "minimum": 3, "maximum": 45},
        "max_friction_sl_ratio": {"type": "NUMBER", "minimum": 0.05, "maximum": 0.25},
    },
    "required": [
        "economic_mechanism",
        "orthogonality_justification",
        "falsification_criteria",
        "target_regimes",
        "toxic_regimes",
        "strategy_id",
        "family",
        "asset_basket",
        "timeframe",
        "direction_mode",
        "payoff_profile",
        "crisis_hedge",
        "entry_rules",
        "sl_atr_mult",
        "tp_atr_mult",
        "exit_style",
        "max_hold_bars",
        "max_friction_sl_ratio",
    ],
}


def apply_causal_factor_transform(series: np.ndarray, mode: Literal["zscore_60", "pctile_120"]) -> np.ndarray:
    """Strictly causal rolling normalization using only historical window up to index ``i`` (no lookahead)."""
    arr = np.asarray(series, dtype=np.float64)
    if arr.size == 0:
        return np.empty(0, dtype=np.float64)
    if mode == "zscore_60":
        s = pd.Series(arr, dtype=float)
        mu = s.rolling(60, min_periods=30).mean()
        sd = s.rolling(60, min_periods=30).std(ddof=1).replace(0.0, np.nan)
        return ((s - mu) / sd).to_numpy(dtype=np.float64)
    out = np.full(arr.size, np.nan, dtype=np.float64)
    for i in range(59, arr.size):
        cur = arr[i]
        if not math.isfinite(cur):
            continue
        win = arr[max(0, i - 119) : i + 1]
        fin = win[np.isfinite(win)]
        if fin.size >= 30:
            out[i] = float(np.mean(fin <= cur) * 100.0)
    return out


def evaluate_blueprint_rules_at_bar(
    blueprint: ParametricStrategyBlueprint,
    transformed_factors: dict[str, np.ndarray],
    bar_idx: int,
) -> bool:
    """Evaluate all FactorRules strictly on closed bar ``bar_idx - 1`` (fail-closed on missing/NaN)."""
    if bar_idx <= 0:
        return False
    prev_idx = bar_idx - 1
    for rule in blueprint.entry_rules:
        arr = transformed_factors.get(rule.factor_name)
        if arr is None or prev_idx >= arr.size:
            return False
        val = float(arr[prev_idx])
        if not math.isfinite(val):
            return False
        if rule.operator == ">" and not (val > rule.threshold):
            return False
        if rule.operator == ">=" and not (val >= rule.threshold):
            return False
        if rule.operator == "<" and not (val < rule.threshold):
            return False
        if rule.operator == "<=" and not (val <= rule.threshold):
            return False
    return True
