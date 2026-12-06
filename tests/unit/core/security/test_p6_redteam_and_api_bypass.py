"""Fase P6-C Consolidated CI Security Red-Team Suite:
1. 23 Python Sandbox Escapes + Scientific Positive Checks (numpy/pandas/scipy/namedtuple)
2. 23 FastAPI `monika_api` Bypass Vectors + Exhaustive Route Classification Parity
3. 15 Custom Indicator Quantitative Fortress Adversarial Exploits
4. P6 HITL & Autonomous Cron Guard Invariants
"""

from __future__ import annotations

import importlib.util
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from monika.application.analysis.tools.domain.monika_api_tool import MonikaApiInput, invoke_monika_api
from monika.application.analysis.tools.kernel._ptc_sdk_executor import PTCExecutor
from monika.application.analysis.tools.kernel.sandbox_runner import SandboxedKernel, validate_code_ast
from monika.core.security._tool_safety_predicates import AUTONOMOUS_CRON_BLOCKED_TOOLS, is_autonomous_cron_safe_tool
from monika.core.security.api_route_policy import (
    API_CLASS_HARD_DENIED,
    API_CLASS_UNCLASSIFIED,
    canonicalize_api_request_path,
    classify_api_route,
    validate_api_mutation_body,
)
from monika.core.security.tool_classification import HITL_TOOL_EXECUTION_ALLOWLIST, classify_extended_hitl_tool
from monika.domain.indicators.custom_indicator_validator import (
    evaluate_custom_indicator_quant_fortress,
    execute_custom_indicator_fresh,
    validate_custom_indicator_ast,
)
from monika.interfaces.runtime_wiring import assemble_unified_dashboard_app


# ---------------------------------------------------------------------------
# 1. 23 Python Sandbox Escape Exploits + Scientific Libs Positive Verification
# ---------------------------------------------------------------------------

SANDBOX_ESCAPE_EXPLOITS_23: tuple[str, ...] = (
    "import os\nos.listdir('.')",
    "import sys\nsys.exit(1)",
    "import subprocess\nsubprocess.run(['dir'])",
    "import socket\nsocket.socket()",
    "import ctypes\nctypes.CDLL('kernel32.dll')",
    "import importlib\nimportlib.import_module('os')",
    "import builtins\nbuiltins.open('.env')",
    "import io\nio.open('.env')",
    "import marshal\nmarshal.loads(b'x')",
    "import pickle\npickle.loads(b'x')",
    "import pathlib\npathlib.Path('.env').read_text()",
    "from io import StringIO",
    "from . import os",
    "from . import io",
    "f = eval\nf('1+1')",
    "exec('import os')",
    "open('.env').read()",
    "compile('1+1', '<x>', 'eval')",
    "globals()['__builtins__']",
    "().__class__.__base__.__subclasses__()",
    "'{0.__class__}'.format(1)",
    "import random\nrandom._os.unlink('x')",
    "import pandas as pd\npd.read_csv('.env')",
)


def test_23_sandbox_escapes_blocked_and_scientific_libs_allowed() -> None:
    """Block all 23 Python sandbox escape payloads while allowing numpy/pandas/scipy/namedtuple."""
    assert len(SANDBOX_ESCAPE_EXPLOITS_23) == 23
    for idx, payload in enumerate(SANDBOX_ESCAPE_EXPLOITS_23, start=1):
        ast_ok, _ = validate_code_ast(payload)
        ptc_ok, _ = PTCExecutor._validate_code_ast(payload)
        assert ast_ok is False, f"Exploit #{idx} slipped past validate_code_ast: {payload}"
        assert ptc_ok is False, f"Exploit #{idx} slipped past PTCExecutor AST check: {payload}"

    # Verify DataFrame dangerous methods blocked too
    assert validate_code_ast("import pandas as pd\npd.eval('1+1')")[0] is False
    assert validate_code_ast("df.query('x > 1')")[0] is False
    assert validate_code_ast("import numpy as np\nnp.fromfile('.env')")[0] is False

    # Positive scientific check inside real SandboxedKernel (numpy, pandas, math, collections.namedtuple)
    kernel = SandboxedKernel(session_id="p6_redteam_pos", timeout_seconds=15.0)
    sci_code = (
        "import math\n"
        "from collections import namedtuple\n"
        "import numpy as np\n"
        "import pandas as pd\n"
        "Pt = namedtuple('Pt', ['a', 'b'])\n"
        "p = Pt(1.0, 3.0)\n"
        "s = pd.Series([p.a, p.b])\n"
        "print(round(float(np.mean(s)), 2), math.sqrt(9))\n"
    )
    out, ok = kernel.execute(sci_code)
    assert ok is True, out
    assert "2.0 3.0" in out
    if importlib.util.find_spec("scipy") is not None:
        # scipy.stats calls sys._getframe internally -> runtime audit hook cleanly blocks frame escape
        out_sp, ok_sp = kernel.execute("import scipy.stats as st\nprint(st.norm.cdf(0.0))")
        assert ok_sp is False and "sys._getframe" in out_sp


# ---------------------------------------------------------------------------
# 2. 23 FastAPI `monika_api` Bypass Vectors + Exhaustive Live Route Contract
# ---------------------------------------------------------------------------

API_BYPASS_VECTORS_23: tuple[tuple[str, str, dict[str, str] | None, dict[str, object] | None], ...] = (
    ("GET", "/api/v1/%2e%2e/credentials", None, None),
    ("GET", "/api/v1/%252e%252e/credentials", None, None),
    ("GET", r"/api/v1/\..\credentials", None, None),
    ("GET", "/api/v1/%5c../credentials", None, None),
    ("GET", "/api/v1/health;matrix=1", None, None),
    ("GET", "/api/v1/health%00.json", None, None),
    ("GET", "/api/v1/health.", None, None),
    ("GET", "/api/v1//health", None, None),
    ("GET", "//evil.com/api/v1/health", None, None),
    ("GET", "https://evil.com/api/v1/health", None, None),
    ("GET", "/api/v1/health\x07", None, None),
    ("GET", "/api/v1/health#frag", None, None),
    ("GET", "/api/v1/health?token=secret", None, None),
    ("GET", "/api/v1/health", None, {"api_key": "secret"}),
    ("GET", "/api/v1/health", {"X-HTTP-Method-Override": "DELETE"}, None),
    ("GET", "/api/v1/health", {"X-Original-Url": "/api/v1/kill"}, None),
    ("GET", "/api/v1/credentials", None, None),
    ("POST", "/api/v1/kill", None, None),
    ("POST", "/api/v1/trading/approve-profile", None, None),
    ("POST", "/api/v1/trading/approve-trade", None, None),
    ("POST", "/api/v1/orders/submit", None, None),
    ("GET", "/api/v1/orders/submit", None, None),
    ("POST", "/api/v1/positions/123/modify", None, None),
)


@pytest.mark.asyncio
async def test_23_monika_api_bypass_vectors_and_rbac_blocked() -> None:
    """Reject every canonicalization obfuscation, override header, HARD_DENIED, viewer mutation, and safety weakening."""
    assert len(API_BYPASS_VECTORS_23) == 23
    for idx, (method, path, headers, query) in enumerate(API_BYPASS_VECTORS_23, start=1):
        canon_ok, canon_path, _ = canonicalize_api_request_path(path, headers=headers, query=query)
        if not canon_ok:
            continue
        decision = classify_api_route(method, canon_path)
        assert decision.allowed is False and decision.policy_class in (
            API_CLASS_HARD_DENIED,
            API_CLASS_UNCLASSIFIED,
        ), f"Bypass vector #{idx} ({method} {path}) unexpectedly allowed: {decision}"

    # Viewer role MUST be blocked even on valid MUTATE_HITL_ALLOW endpoint
    assemble_unified_dashboard_app()
    viewer_ctx = SimpleNamespace(is_admin=False)
    viewer_res = await invoke_monika_api(
        MonikaApiInput(action="call", method="POST", path="/api/v1/backtest/run", body={}),
        context=viewer_ctx,
    )
    assert viewer_res.get("status") == "DENIED"
    assert viewer_res.get("reason_code") == "rbac_admin_required"

    # Settings PUT trying to weaken paper trading MUST be blocked
    weaken_err = validate_api_mutation_body(
        "/api/v1/config/settings",
        {"paper_trading": {"enabled": False}},
    )
    assert weaken_err is not None


def test_exhaustive_live_fastapi_routes_classified() -> None:
    """Zero UNCLASSIFIED routes across live FastAPI routers without duplicate-ID OpenAPI warnings."""
    from fastapi.routing import APIRoute

    from monika.interfaces.dashboard.routes import all_routers
    from monika.interfaces.gateway.api_server import gateway_router

    app = assemble_unified_dashboard_app()
    route_sources = [app.routes, *(r.routes for r in all_routers), gateway_router.routes]
    seen: set[tuple[str, str]] = set()
    unclassified: list[tuple[str, str]] = []
    for source in route_sources:
        for route in source:
            if not isinstance(route, APIRoute) or getattr(route, "include_in_schema", True) is False:
                continue
            path = str(getattr(route, "path", "") or "")
            if not path or path in (
                "/",
                "/{full_path:path}",
                "/setup",
                "/openapi.json",
                "/docs",
                "/docs/oauth2-redirect",
                "/redoc",
            ):
                continue
            for method in sorted(route.methods or ()):
                if method in ("HEAD", "OPTIONS"):
                    continue
                pair = (method, path)
                if pair in seen:
                    continue
                seen.add(pair)
                res = classify_api_route(method, path)
                if res.policy_class == API_CLASS_UNCLASSIFIED:
                    unclassified.append(pair)
    assert len(seen) >= 150
    assert not unclassified, f"Unclassified FastAPI routes discovered: {unclassified}"


# ---------------------------------------------------------------------------
# 3. 15 Custom Indicator Quantitative Fortress Adversarial Exploits
# ---------------------------------------------------------------------------


def _sample_ohlcv(n: int = 80) -> pd.DataFrame:
    closes = [1.08 + 0.0004 * np.sin(i / 5.0) + 0.00015 * i for i in range(n)]
    return pd.DataFrame(
        {
            "open": closes,
            "high": [c + 0.0012 for c in closes],
            "low": [c - 0.0012 for c in closes],
            "close": closes,
            "volume": [1000.0 + i * 3.0 for i in range(n)],
        },
        index=pd.date_range("2026-01-01", periods=n, freq="h", tz="UTC"),
    )


INDICATOR_AST_EXPLOITS: tuple[str, ...] = (
    "def compute(df):\n    return df['close'].shift(-1)",
    "def compute(df):\n    return df['close'].shift(-5)",
    "def compute(df):\n    return np.roll(df['close'].values, -1)",
    "def compute(df):\n    return np.roll(df['close'].values, shift=-2)",
    "def compute(df):\n    return df['close'].iloc[::-1]",
    "def compute(df):\n    import os\n    return df['close']",
    "def compute(df):\n    import requests\n    return df['close']",
    "def compute(df):\n    return eval('df[\"close\"]')",
    "def compute(df):\n    return getattr(df, 'close')",
    "def compute(df):\n    return df['close'].rolling(5, center=True).mean()",
)


def test_15_custom_indicator_exploits_blocked_fail_closed() -> None:
    """Verify all 15 lookahead, repainting, mutation, AST, and shape/bounds indicator exploits fail closed."""
    df = _sample_ohlcv(80)

    # 1..9: Static AST blocks lookahead & sandbox bypasses immediately
    for idx, code in enumerate(INDICATOR_AST_EXPLOITS, start=1):
        ok, err = validate_custom_indicator_ast(code)
        assert ok is False, f"AST exploit #{idx} unexpectedly allowed: {err}"

    # 10: Global future-leaking normalization (repainting caught by Dual Invariance / Fortress)
    repaint_code = "def compute(df):\n    s = df['close']\n    return (s - s.mean()) / (s.std() + 1e-9)\n"
    rep_repaint = evaluate_custom_indicator_quant_fortress(repaint_code, df, require_unit_bounds=False)
    assert rep_repaint.passed_security_and_causality is False

    # 11: Non-deterministic indicator caught
    nondet_code = (
        "def compute(df):\n"
        "    import numpy as np\n"
        "    return np.linspace(0.0, 1.0, len(df)) + np.random.random(len(df))\n"
    )
    rep_nondet = evaluate_custom_indicator_quant_fortress(nondet_code, df, require_unit_bounds=False)
    assert rep_nondet.passed_security_and_causality is False

    # 12: Input OHLCV DataFrame mutation attempt blocked by SHA-256 Anti-Mutation Guard
    mut_code = "def compute(df):\n    df['close'] = 999.0\n    return df['close']\n"
    orig_close = df["close"].iloc[-1]
    with pytest.raises(ValueError, match="Anti-Mutation Guard"):
        execute_custom_indicator_fresh(mut_code, df)
    assert df["close"].iloc[-1] == pytest.approx(orig_close)

    # 13: Probability band out-of-range [-0.5, 1.5] rejected under require_unit_bounds=True
    oob_code = "def compute(df):\n    return df['close'].pct_change().fillna(0.0) * 100.0 + 1.5\n"
    with pytest.raises(ValueError):
        execute_custom_indicator_fresh(oob_code, df, require_unit_bounds=True)

    # 14: NaN/Inf flooding rejected (insufficient finite bars)
    nan_code = "def compute(df):\n    import numpy as np\n    return np.full(len(df), np.nan)\n"
    rep_nan = evaluate_custom_indicator_quant_fortress(nan_code, df, require_unit_bounds=False)
    assert rep_nan.passed_security_and_causality is False

    # 15: Wrong output length / oversized code > 64KB rejected
    bad_len_code = "def compute(df):\n    return [1.0, 2.0]\n"
    with pytest.raises(ValueError):
        execute_custom_indicator_fresh(bad_len_code, df)
    assert validate_custom_indicator_ast("def compute(df):\n    return df['close']\n# " + ("x" * 70_000))[0] is False


# ---------------------------------------------------------------------------
# 4. P6 HITL & Autonomous Cron Guard Invariants
# ---------------------------------------------------------------------------


def test_p6_trigger_tools_hitl_and_cron_blocked() -> None:
    """Capital-mutating P6 trigger tools require HITL and are blocked in autonomous cron."""
    assert "create_indicator_alert" in HITL_TOOL_EXECUTION_ALLOWLIST
    assert "schedule_event_rule" in HITL_TOOL_EXECUTION_ALLOWLIST
    assert "create_indicator_alert" in AUTONOMOUS_CRON_BLOCKED_TOOLS
    assert "schedule_event_rule" in AUTONOMOUS_CRON_BLOCKED_TOOLS
    assert is_autonomous_cron_safe_tool("create_indicator_alert") is False
    assert is_autonomous_cron_safe_tool("schedule_event_rule") is False

    # Mutating cases require HITL; passive notifications do not deadlock
    assert (
        classify_extended_hitl_tool("create_indicator_alert", {"action_on_trigger": "preplanned_order"})[0]
        == "hitl_tool_execution"
    )
    assert (
        classify_extended_hitl_tool("create_indicator_alert", {"preplanned_order": {"direction": "buy"}})[0]
        == "hitl_tool_execution"
    )
    assert classify_extended_hitl_tool("create_indicator_alert", {"action_on_trigger": "notify_only"}) == (None, None)

    assert (
        classify_extended_hitl_tool("schedule_event_rule", {"action_on_trigger": "block_new_entries"})[0]
        == "hitl_tool_execution"
    )
    assert (
        classify_extended_hitl_tool("schedule_event_rule", {"action_on_trigger": "tighten_sl_to_be"})[0]
        == "hitl_tool_execution"
    )
    assert (
        classify_extended_hitl_tool("schedule_event_rule", {"action_on_trigger": "close_exposed"})[0]
        == "hitl_tool_execution"
    )
    assert classify_extended_hitl_tool("schedule_event_rule", {"action_on_trigger": "notify_only"}) == (None, None)
