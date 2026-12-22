"""Wave 15G tests closing exact residual gaps in domain/indicators/primitives/time_series.py."""

from __future__ import annotations

import importlib.util
from pathlib import Path
import sys

import numpy as np
import pandas as pd
import pytest

from monika.core.native import rust_bridge as rb_mod
from monika.domain.indicators.primitives import time_series as ts_mod


def test_time_series_bottleneck_missing_and_rust_series_fallbacks(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers time_series.py: 26-27 (bottleneck ImportError), 61 (ts_rank 2D rust Series path),
    # 375 (ts_argmax numpy fallback), 420 (ts_argmin numpy fallback)
    had_bn = "bottleneck" in sys.modules
    prev_bn = sys.modules.get("bottleneck")
    sys.modules["bottleneck"] = None
    try:
        spec = importlib.util.spec_from_file_location("_ts_no_bn_wave15g", Path(ts_mod.__file__))
        assert spec is not None and spec.loader is not None
        mod_no_bn = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod_no_bn)
        assert mod_no_bn.HAS_BOTTLENECK is False
        assert mod_no_bn.bn is None
    finally:
        if had_bn:
            sys.modules["bottleneck"] = prev_bn
        else:
            sys.modules.pop("bottleneck", None)

    s = pd.Series([1.0, 3.0, 2.0, 4.0], name="px")
    monkeypatch.setattr(rb_mod, "ts_rank_f64", lambda *_a, **_k: None)
    monkeypatch.setattr(rb_mod, "ts_op_2d_f64", lambda arr, *_a, **_k: np.ones((arr.shape[0], 1), dtype=float))
    ranked = ts_mod.ts_rank(s, 2)
    assert isinstance(ranked, pd.Series) and ranked.name == "px" and float(ranked.iloc[-1]) == 1.0

    monkeypatch.setattr(rb_mod, "ts_argmax_f64", lambda *_a, **_k: None)
    monkeypatch.setattr(rb_mod, "ts_argmin_f64", lambda *_a, **_k: None)
    monkeypatch.setattr(rb_mod, "ts_op_2d_f64", lambda *_a, **_k: None)
    monkeypatch.setattr(ts_mod, "HAS_BOTTLENECK", False)
    amx = ts_mod.ts_argmax(s, 2)
    amn = ts_mod.ts_argmin(s, 2)
    assert isinstance(amx, pd.Series) and float(amx.iloc[-1]) == 1.0
    assert isinstance(amn, pd.Series) and float(amn.iloc[-1]) == 0.0
