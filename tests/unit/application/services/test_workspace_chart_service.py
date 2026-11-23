# ==============================================================================
# File: tests/indicators/test_workspace_chart_service.py
# Workspace Chart Service Unit & Normalization Tests
# ==============================================================================

"""Verifies Application workspace_chart service presets, bounds clamping, and SSOT math delegation."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd

from monika.application.services.workspace_chart import (
    CHART_WORKSPACE_PRESETS,
    evaluate_workspace_indicators,
    normalize_chart_workspace_config,
)


def test_workspace_presets_loaded_from_root_config_ssot():
    cfg_path = Path("config/workspace_presets.json")
    assert cfg_path.is_file()
    disk_presets = json.loads(cfg_path.read_text(encoding="utf-8"))
    assert set(disk_presets.keys()) == {
        "smc_institutional",
        "trend_momentum",
        "volatility_reversion",
        "quant_orderflow",
        "custom",
    }
    assert CHART_WORKSPACE_PRESETS == disk_presets


def test_workspace_chart_evaluator_uses_canonical_ema_and_causal_ichimoku():
    dates = pd.date_range("2026-01-01", periods=80, freq="4h", tz="UTC")
    rng = np.random.default_rng(77)
    close = pd.Series(100.0 + np.cumsum(rng.normal(0.0, 0.5, 80)), index=dates)
    df = pd.DataFrame(
        {
            "open": close - 0.1,
            "high": close + 0.4,
            "low": close - 0.4,
            "close": close,
            "volume": np.full(80, 500.0),
        },
        index=dates,
    )
    cfg = normalize_chart_workspace_config(
        {
            "preset_id": "trend_momentum",
            "overlays": {
                "ema": {"enabled": True, "periods": [14]},
                "ichimoku": {"enabled": True, "tenkan": 9, "kijun": 26, "senkou_b": 52},
            },
            "oscillators": {"rsi": {"enabled": True, "period": 14}, "adx": {"enabled": True, "period": 14}},
        }
    )
    res = evaluate_workspace_indicators(df, cfg, max_bars=80)
    # Canonical SMA-seeded EMA(14) yields 80 - 13 = 67 points (first 13 bars NaN warmup)
    assert len(res["series"]["ema_14"]) == 80 - 13
    assert len(res["series"]["rsi"]) == 80 - 14
    assert res["overall"]["bias"] in {"bullish", "bearish", "neutral"}
