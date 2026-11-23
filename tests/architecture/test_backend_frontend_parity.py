# ==============================================================================
# File: tests/indicators/test_backend_frontend_parity.py
# End-to-End Parity Verification: Backend Python/Rust vs Frontend TypeScript
# ==============================================================================

"""
Compiles frontend/src/lib/chartWorkspaceHelpers.ts with esbuild and verifies
exact equality of Backend & Frontend workspace presets (Wave 5 SSOT: duplicate
chartIndicatorsClientMath.ts remains retired).
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from monika.application.services.workspace_chart import CHART_WORKSPACE_PRESETS


def _run_frontend_ts_eval(tmp_path: Path) -> dict:
    frontend_dir = Path("frontend").resolve()
    esbuild_js = frontend_dir / "node_modules" / "esbuild" / "lib" / "main.js"
    assert esbuild_js.is_file(), "frontend/node_modules/esbuild/lib/main.js must be installed (npm ci)"

    legacy_math = (frontend_dir / "src" / "lib" / "chartIndicatorsClientMath.ts").resolve()
    assert not legacy_math.exists(), "Duplicate chartIndicatorsClientMath.ts must remain deleted (Wave 5 SSOT)"

    ts_src = (frontend_dir / "src" / "lib" / "chartWorkspaceHelpers.ts").resolve()
    bundle_out = tmp_path / "workspace_helpers.mjs"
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
import * as helpersMod from {json.dumps(bundle_out.as_uri())};
console.log(JSON.stringify({{
  presets: helpersMod.CHART_PRESETS,
}}));
"""
    runner_mjs.write_text(runner_code, encoding="utf-8")
    proc = subprocess.run(["node", str(runner_mjs)], check=True, capture_output=True, text=True)
    return json.loads(proc.stdout)


def test_backend_frontend_presets_and_math_parity(tmp_path: Path):
    fe_res = _run_frontend_ts_eval(tmp_path)

    # Exact Preset SSOT match between Backend workspace_chart.py and Frontend chartWorkspaceHelpers.ts
    fe_presets_norm = {k: {**v} for k, v in fe_res["presets"].items()}
    assert fe_presets_norm == CHART_WORKSPACE_PRESETS
