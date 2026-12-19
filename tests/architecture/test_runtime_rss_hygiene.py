# ==============================================================================
# File: tests/architecture/test_runtime_rss_hygiene.py
# Description: Cold-start subprocess proofs guaranteeing heavy Python dependencies
#              (arch, scipy, statsmodels, matplotlib, pandas-via-adapters) stay
#              unloaded during hot native runtime operations (PRD NFR-1).
# ==============================================================================

from __future__ import annotations

import os
import subprocess
import sys


def _run_clean_subprocess(code: str) -> subprocess.CompletedProcess[str]:
    """Run Python in an isolated child process with COVERAGE_PROCESS_START stripped."""
    env = os.environ.copy()
    env.pop("COVERAGE_PROCESS_START", None)
    env.pop("MONIKA_DISABLE_RUST_ACCEL", None)
    env["PYTHONPATH"] = os.path.join(os.getcwd(), "src")
    return subprocess.run(
        [sys.executable, "-c", code],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )


def test_wave1_quant_engines_avoid_heavy_python_imports() -> None:
    script = """
import sys
import numpy as np
import pandas as pd
from monika.application.analysis.calculators.garch_volatility import GarchVolatilityEngine
from monika.application.analysis.calculators.evt_tail_calculator import fit_gpd_tail
from monika.application.backtest.statistical_tests import TimesFMResidualValidator
from monika.domain.risk.portfolio_optimizer import PortfolioOptimizer

rng = np.random.default_rng(7)
rets = rng.normal(0.0, 0.01, 200)
g_res = GarchVolatilityEngine.estimate_garch11(rets, dist="normal")
assert g_res.status == "SUCCESS", g_res

e_res = fit_gpd_tail(rets, quantile_threshold=0.80)
assert e_res.n_exceedances >= 8, e_res

actual = rng.normal(0.0, 1.0, 80)
pred = actual * 0.5 + rng.normal(0.0, 0.5, 80)
r_res = TimesFMResidualValidator.validate_residuals(actual, pred, lags=[1, 3, 5])
assert r_res.status == "SUCCESS", r_res

df = pd.DataFrame(rng.normal(0.001, 0.01, (60, 4)), columns=["A", "B", "C", "D"])
mv = PortfolioOptimizer.mean_variance(df)
hrp = PortfolioOptimizer.hrp(df)
assert mv.converged or len(mv.weights) == 4
assert abs(sum(hrp.weights.values()) - 1.0) < 1e-3

for forbidden in ("arch", "scipy", "statsmodels"):
    assert forbidden not in sys.modules, f"{forbidden} was eagerly imported!"
print("WAVE1_RSS_CLEAN")
"""
    proc = _run_clean_subprocess(script)
    assert proc.returncode == 0, f"stdout={proc.stdout}\nstderr={proc.stderr}"
    assert "WAVE1_RSS_CLEAN" in proc.stdout


def test_wave5_and_wave6_zero_matplotlib_and_lazy_adapters() -> None:
    script = """
import sys
import numpy as np
from monika.infrastructure.adapters import FileAlphaCatalogAdapter
from monika.application.analytics.chart_generator import generate_equity_curve_chart
from monika.application.analytics import _institutional_chart_renderer, _workspace_chart_renderer
from monika.application.analysis.validators import multi_tf_chart_renderer, chart_visual_auditor
from monika.core.native.rust_bridge import render_candlestick_png_f64, render_multi_tf_png_f64

assert FileAlphaCatalogAdapter is not None
buf_empty, _ = generate_equity_curve_chart([], title="EMPTY")
assert buf_empty.getvalue()[:8] == b"\\x89PNG\\r\\n\\x1a\\n"
buf_eq, _ = generate_equity_curve_chart([{"equity": float(10000 + i * 25)} for i in range(10)], title="EQ")
assert buf_eq.getvalue()[:8] == b"\\x89PNG\\r\\n\\x1a\\n"
closes = np.linspace(100.0, 110.0, 20)
p = {"opens": closes - 0.2, "highs": closes + 0.5, "lows": closes - 0.5, "closes": closes, "title": "EURUSD H1"}
assert render_candlestick_png_f64(p, width=640, height=360)[:8] == b"\\x89PNG\\r\\n\\x1a\\n"
assert render_multi_tf_png_f64([p, p, p, p], width=800, height=600, header="MTF")[:8] == b"\\x89PNG\\r\\n\\x1a\\n"

for forbidden in ("matplotlib", "mplfinance", "playwright", "bs4", "arch", "scipy", "statsmodels"):
    assert forbidden not in sys.modules, f"{forbidden} was eagerly imported!"
print("WAVE5_6_RSS_CLEAN")
"""
    proc = _run_clean_subprocess(script)
    assert proc.returncode == 0, f"stdout={proc.stdout}\nstderr={proc.stderr}"
    assert "WAVE5_6_RSS_CLEAN" in proc.stdout
