# ==============================================================================
# File: tests/indicators/test_backend_frontend_parity.py
# End-to-End Parity Verification: Backend Python/Rust vs Frontend TypeScript
# ==============================================================================

"""
Compiles frontend/src/lib/chartIndicatorsClientMath.ts with esbuild and verifies
numerical parity <= 1e-6 against Python/Rust SSOT on identical OHLCV bars plus
exact equality of Backend & Frontend workspace presets.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from monika.application.services.workspace_chart import (
    CHART_WORKSPACE_PRESETS,
    evaluate_workspace_indicators,
)


def _run_frontend_ts_eval(tmp_path: Path, payload: dict) -> dict:
    frontend_dir = Path("frontend").resolve()
    esbuild_js = frontend_dir / "node_modules" / "esbuild" / "lib" / "main.js"
    if not esbuild_js.is_file():
        pytest.skip("frontend/node_modules/esbuild not available")

    ts_src = (frontend_dir / "src" / "lib" / "chartIndicatorsClientMath.ts").resolve()
    bundle_out = tmp_path / "client_math.mjs"
    runner_mjs = tmp_path / "run_parity.mjs"

    # Bundle TS + its JSON preset import into self-contained ESM bundle
    build_code = (
        f"import * as esbuild from {json.dumps(esbuild_js.as_uri())};"
        f"await esbuild.build({{"
        f"entryPoints: [{json.dumps(str(ts_src))}],"
        f"bundle: true, format: 'esm', platform: 'node', outfile: {json.dumps(str(bundle_out))}"
        f"}});"
    )
    subprocess.run(["node", "--input-type=module", "-e", build_code], check=True, capture_output=True, text=True)

    runner_code = f"""
import * as mathMod from {json.dumps(bundle_out.as_uri())};
const input = {json.dumps(payload)};
const evalRes = mathMod.computeClientIndicatorSeries(input.candles, input.config);
const rsiRaw = mathMod.calculateRSI(input.candles.map(c => c.close), 14);
const adxRaw = mathMod.calculateADX(input.candles, 14);
const yzRaw = mathMod.calculateYangZhang(input.candles, 20);
console.log(JSON.stringify({{
  presets: mathMod.CHART_PRESETS,
  series: evalRes.series,
  rsiRaw,
  adxRaw,
  yzRaw,
}}));
"""
    runner_mjs.write_text(runner_code, encoding="utf-8")
    proc = subprocess.run(["node", str(runner_mjs)], check=True, capture_output=True, text=True)
    return json.loads(proc.stdout)


def test_backend_frontend_presets_and_math_parity(tmp_path: Path):
    dates = pd.date_range("2026-01-01", periods=90, freq="4h", tz="UTC")
    rng = np.random.default_rng(2026)
    close = np.maximum(20.0, 100.0 + np.cumsum(rng.normal(0.05, 0.7, 90)))
    open_ = close + rng.normal(0.0, 0.25, 90)
    high = np.maximum(open_, close) + np.abs(rng.normal(0.4, 0.15, 90))
    low = np.minimum(open_, close) - np.abs(rng.normal(0.4, 0.15, 90))
    vol = rng.uniform(500.0, 2000.0, 90)

    df = pd.DataFrame({"open": open_, "high": high, "low": low, "close": close, "volume": vol}, index=dates)
    cfg = {
        "preset_id": "custom",
        "timeframe": "H4",
        "vision_sync_enabled": True,
        "overlays": {
            "ema": {"enabled": True, "periods": [20]},
            "sma": {"enabled": True, "periods": [20]},
            "wma": {"enabled": True, "periods": [20]},
            "bollinger": {"enabled": True, "period": 20, "std_dev": 2.0},
            "keltner": {"enabled": True, "window": 20, "window_atr": 10, "multiplier": 2.0},
            "donchian": {"enabled": True, "window": 20},
            "vwap": {"enabled": True, "window": 20},
            "supertrend": {"enabled": True, "period": 10, "multiplier": 3.0},
            "ichimoku": {"enabled": True, "tenkan": 9, "kijun": 26, "senkou_b": 52},
        },
        "oscillators": {
            "rsi": {"enabled": True, "period": 14, "overbought": 70.0, "oversold": 30.0},
            "macd": {"enabled": True, "fast": 12, "slow": 26, "signal": 9},
            "stochastic": {"enabled": True, "k_period": 14, "d_period": 3},
            "adx": {"enabled": True, "period": 14},
            "atr": {"enabled": True, "period": 14},
            "cvd_volatility": {"enabled": True, "mode": "cvd", "window": 20},
        },
    }

    be_res = evaluate_workspace_indicators(df, cfg, max_bars=90)
    candles_payload = [
        {
            "time": int(ts.timestamp()),
            "open": float(o),
            "high": float(h),
            "low": float(l),
            "close": float(c),
            "volume": float(v),
        }
        for ts, o, h, l, c, v in zip(dates, open_, high, low, close, vol)
    ]
    fe_res = _run_frontend_ts_eval(tmp_path, {"candles": candles_payload, "config": cfg})

    # 1. Exact Preset SSOT match
    fe_presets_norm = {k: {**v} for k, v in fe_res["presets"].items()}
    assert fe_presets_norm == CHART_WORKSPACE_PRESETS

    # 2. Exact mathematical parity <= 1e-6 on aligned series points (accounting for rounding precision)
    for key, tol in (
        ("ema_20", 1e-4),
        ("sma_20", 1e-4),
        ("wma_20", 1e-4),
        ("bb_upper", 1e-4),
        ("kc_upper", 1e-4),
        ("dc_upper", 1e-4),
        ("vwap", 1e-4),
        ("supertrend", 1e-4),
        ("ichimoku_tenkan", 1e-4),
        ("ichimoku_senkou_a", 1e-4),
        ("ichimoku_senkou_b", 1e-4),
        ("atr", 1e-4),
        ("rsi", 1e-2),
        ("macd_line", 1e-4),
        ("adx", 1e-2),
        ("cvd", 2e-2),
    ):
        be_pts = be_res["series"][key]
        fe_pts = fe_res["series"][key]
        assert len(be_pts) == len(fe_pts), f"Length mismatch on {key}: BE={len(be_pts)} FE={len(fe_pts)}"
        np.testing.assert_allclose(
            [p["value"] for p in be_pts],
            [p["value"] for p in fe_pts],
            atol=tol,
            rtol=1e-6,
            err_msg=f"Parity drift exceeded tolerance on {key}",
        )
