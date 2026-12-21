# ==============================================================================
# File: tests/test_api_frontend_contract.py
# Description: Automated Frontend-Backend API Contract & Route Parity Tests
# ==============================================================================

"""
Verification of API v1 contract consistency between frontend client and backend routes.

Ensures:
1. Every endpoint path invoked by frontend/src/lib/api.ts exists on the FastAPI backend.
2. All backend routes are properly prefixed with /api/v1 (except root websockets and documentation).
3. Automated OpenAPI TypeScript generator contract verification (--check mode).
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Set

import pytest
from fastapi.routing import APIRoute

ROOT_DIR = next(p for p in Path(__file__).resolve().parents if (p / "pyproject.toml").is_file())
OPENAPI_TS_PATH = ROOT_DIR / "frontend" / "src" / "types" / "openapi.ts"
OPENAPI_JSON_PATH = ROOT_DIR / "frontend" / "src" / "types" / "openapi.json"
FRONTEND_LIB_DIR = ROOT_DIR / "frontend" / "src" / "lib"


@pytest.fixture(scope="module")
def dashboard_app() -> Any:
    """Assemble the FastAPI dashboard app lazily at module scope (avoids 5.4s collection cost per worker)."""
    from monika.interfaces.runtime_wiring import assemble_unified_dashboard_app

    return assemble_unified_dashboard_app()


def extract_frontend_api_paths() -> Set[tuple[str, str]]:
    """Parse frontend OpenAPI types and typed API modules to extract (HTTP Method, URL path) tuples."""
    assert OPENAPI_TS_PATH.is_file(), "frontend/src/types/openapi.ts must exist (run scripts/generate_openapi_types.py)"
    lib_files = sorted(FRONTEND_LIB_DIR.glob("api*.ts"))
    assert lib_files, "frontend/src/lib/api*.ts modules must exist"

    calls: Set[tuple[str, str]] = set()
    # 1. OpenAPI typed paths interface (`"/api/v1/...": { get: ...; post?: ... }`)
    openapi_text = OPENAPI_TS_PATH.read_text(encoding="utf-8")
    path_block_re = re.compile(r'["\'](/api/v1[^"\']*)["\']:\s*\{([^}]*)\}', re.S)
    for raw_path, body in path_block_re.findall(openapi_text):
        rel = raw_path.removeprefix("/api/v1") or "/"
        norm = re.sub(r"\{[a-zA-Z0-9_]+\}", "{param}", rel).rstrip("/")
        for verb in re.findall(r"\b(get|post|put|delete|patch)\??:", body):
            if norm:
                calls.add((verb.upper(), norm))

    # 2. Client call sites across frontend/src/lib/api*.ts
    pattern_plain = re.compile(
        r"""(apiGet|apiPost|apiPut|apiPatch|apiDel|get|post|put|delete|patch)<[^>]*>\(\s*['"](/[^'"]+)['"]"""
    )
    pattern_template = re.compile(
        r"""(apiGet|apiPost|apiPut|apiPatch|apiDel|get|post|put|delete|patch)<[^>]*>\(\s*`(/[^`\n\r]+)"""
    )
    verb_map = {"apiGet": "GET", "apiPost": "POST", "apiPut": "PUT", "apiPatch": "PATCH", "apiDel": "DELETE"}
    for lib_file in lib_files:
        content = lib_file.read_text(encoding="utf-8")
        for fn_name, m in pattern_plain.findall(content):
            cleaned = m.split("?")[0].rstrip("/")
            if cleaned:
                calls.add((verb_map.get(fn_name, fn_name.upper()), cleaned))
        for fn_name, raw_line in pattern_template.findall(content):
            base = re.sub(r"\$\{[^}]*\?.*", "", raw_line)
            base = base.split("?")[0]
            base = re.sub(r"\$\{qs.*", "", base)
            norm = re.sub(r"\$\{[^}]+\}", "{param}", base).rstrip("`").rstrip("/")
            if norm:
                calls.add((verb_map.get(fn_name, fn_name.upper()), norm))

    return calls


def extract_all_app_routes(router_or_app: Any) -> list[APIRoute]:
    """Recursively extract all APIRoute instances from FastAPI application or router, traversing nested routers."""
    collected: list[APIRoute] = []
    visited: set[int] = set()

    def _recurse(item: Any) -> None:
        item_id = id(item)
        if item_id in visited:
            return
        visited.add(item_id)

        if isinstance(item, APIRoute):
            collected.append(item)
            return

        if hasattr(item, "original_router"):
            _recurse(item.original_router)

        if hasattr(item, "routes"):
            for sub_item in item.routes:
                _recurse(sub_item)

    _recurse(router_or_app)
    return collected


def get_backend_routes(app_instance: Any) -> Set[str]:
    """Extract all registered paths from FastAPI app routes."""
    paths: Set[str] = set()
    for route in extract_all_app_routes(app_instance):
        # Normalize path parameters (including Starlette converters like {id:path}) to {param}
        norm = re.sub(r"\{[a-zA-Z0-9_]+(?::[^}]+)?\}", "{param}", route.path).rstrip("/")
        paths.add(norm)
    return paths


def test_api_v1_route_prefix_compliance(dashboard_app: Any):
    """Verify that all REST API routes are mounted under /api/v1 (or /setup)."""
    exempt_paths = {
        "",
        "/setup",
        "/api/docs",
        "/api/redoc",
        "/openapi.json",
        "/health",  # gateway health
        "/v1/status",  # gateway status
        "/v1/models",  # gateway openai
        "/v1/chat/completions",  # gateway openai
        "/webhooks/tradingview",  # gateway legacy hook
        "/webhooks/ingress",  # gateway legacy hook
        "/{full_path:path}",  # SPA fallback catch-all
    }

    violating_routes = []
    for route in extract_all_app_routes(dashboard_app):
        p = route.path.rstrip("/")
        if p in exempt_paths:
            continue
        if not p.startswith("/api/v1"):
            violating_routes.append((route.methods, route.path))

    assert not violating_routes, f"Found unversioned API routes without /api/v1 prefix: {violating_routes}"


def test_frontend_routes_exist_on_backend(dashboard_app: Any):
    """Verify that every endpoint invoked in frontend/src/lib/api.ts maps to a registered backend route and method."""
    frontend_calls = extract_frontend_api_paths()

    # Collect registered (methods, normalized_path)
    backend_routes: dict[str, set[str]] = {}
    for route in extract_all_app_routes(dashboard_app):
        norm = re.sub(r"\{[a-zA-Z0-9_]+(?::[^}]+)?\}", "{param}", route.path).rstrip("/")
        if norm not in backend_routes:
            backend_routes[norm] = set()
        backend_routes[norm].update(route.methods)

    unmatched_calls = []
    for verb, raw in frontend_calls:
        target = f"/api/v1{raw}".rstrip("/")
        target_norm = re.sub(r"\{[a-zA-Z0-9_]+\}", "{param}", target)

        if target_norm in backend_routes:
            if verb in backend_routes[target_norm]:
                continue
            unmatched_calls.append(
                (verb, raw, f"Method {verb} not allowed on route (Registered: {backend_routes[target_norm]})")
            )
            continue

        # Check if route with param matches
        matched_prefix = False
        for b_path, b_methods in backend_routes.items():
            if b_path.endswith("{param}") and target_norm.startswith(b_path[:-7]):
                if verb in b_methods:
                    matched_prefix = True
                    break
        if matched_prefix:
            continue

        unmatched_calls.append((verb, raw, f"Route {target_norm} does not exist on backend"))

    assert not unmatched_calls, f"Frontend calls unmatched endpoints on backend: {unmatched_calls}"


def test_openapi_contract_generation_check(dashboard_app: Any):
    """Verify openapi.json and openapi.ts match FastAPI schema with zero drift and 100% response_model coverage."""
    from scripts.generate_openapi_types import (
        _normalize_openapi_spec,
        check_response_model_coverage,
        generate_typescript,
    )

    checked, uncovered = check_response_model_coverage(dashboard_app)
    assert not uncovered, f"{len(uncovered)} routes missing explicit response_model: {uncovered}"
    assert checked > 0

    spec = _normalize_openapi_spec(dashboard_app.openapi())
    spec_json = json.dumps(spec, indent=2, sort_keys=True) + "\n"
    ts_code = generate_typescript(spec)

    assert OPENAPI_JSON_PATH.exists(), f"{OPENAPI_JSON_PATH} must exist"
    assert OPENAPI_JSON_PATH.read_text(encoding="utf-8") == spec_json, (
        "openapi.json is out of sync with FastAPI schema (run scripts/generate_openapi_types.py)"
    )
    assert OPENAPI_TS_PATH.exists(), f"{OPENAPI_TS_PATH} must exist"
    assert OPENAPI_TS_PATH.read_text(encoding="utf-8") == ts_code, (
        "openapi.ts is out of sync with FastAPI schema (run scripts/generate_openapi_types.py)"
    )


def test_adr005_openapi_ssot_strict_typescript_and_panel_invariants():
    """Enforce ADR-005 SSOT consumption, strict TS, retirement of legacy api.ts, and frontend panel honesty."""
    import json

    frontend_dir = ROOT_DIR / "frontend"
    openapi_ts = frontend_dir / "src" / "types" / "openapi.ts"
    legacy_api_ts = frontend_dir / "src" / "types" / "api.ts"
    tsconfig_app = frontend_dir / "tsconfig.app.json"
    api_client_ts = frontend_dir / "src" / "lib" / "apiClient.ts"
    api_ts = frontend_dir / "src" / "lib" / "api.ts"

    assert openapi_ts.exists(), "frontend/src/types/openapi.ts must exist"
    assert not legacy_api_ts.exists(), "Legacy handwritten frontend/src/types/api.ts must stay deleted"

    ts_raw = tsconfig_app.read_text(encoding="utf-8")
    # Strip // comments if tsconfig has any
    ts_clean = re.sub(r"/\*.*?\*/", "", ts_raw, flags=re.S)
    ts_clean = re.sub(r"^\s*//.*$", "", ts_clean, flags=re.M)
    ts_cfg = json.loads(ts_clean)
    assert ts_cfg["compilerOptions"]["strict"] is True

    api_bundle = api_ts.read_text(encoding="utf-8") + "\n" + api_client_ts.read_text(encoding="utf-8")
    assert "types/openapi" in api_bundle

    # Frontend regression invariants for audited React panels
    backtest_launch = (
        frontend_dir / "src" / "components" / "panels" / "backtest" / "BacktestLaunchAndRunsRow.tsx"
    ).read_text(encoding="utf-8")
    assert "win_rate_pct" in backtest_launch
    assert "win_rate_pct * 100" not in backtest_launch
    assert "max_drawdown_pct * 100" not in backtest_launch

    signals_panel = (frontend_dir / "src" / "components" / "panels" / "SignalsTriggersPanel.tsx").read_text(
        encoding="utf-8"
    )
    assert "executed_count" in signals_panel
    assert "<ConfirmModal" in signals_panel

    risk_panel = (frontend_dir / "src" / "components" / "panels" / "RiskPanel.tsx").read_text(encoding="utf-8")
    assert "UNVERIFIED" in risk_panel
    assert "EMERGENCY HALT" in risk_panel

    chart_hook = (
        frontend_dir / "src" / "components" / "charts" / "candlestick" / "useChartWorkspaceData.ts"
    ).read_text(encoding="utf-8")
    assert "indicator_series" in chart_hook

    logs_card = (frontend_dir / "src" / "components" / "panels" / "system" / "LiveLogsViewerCard.tsx").read_text(
        encoding="utf-8"
    )
    assert "/ws/logs" in logs_card
    assert "redacted" in logs_card.lower()

    header_tsx = (frontend_dir / "src" / "components" / "layout" / "Header.tsx").read_text(encoding="utf-8")
    assert "EMERGENCY HALT FAILED" in header_tsx
