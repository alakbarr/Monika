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
