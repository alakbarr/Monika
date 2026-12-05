from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from monika.application.analysis.tools.domain import custom_indicator_tool as ci_mod
from monika.application.analysis.tools.domain import monika_api_tool as api_tool_mod
from monika.application.analysis.tools.kernel.code_execution_rpc import (
    DEFAULT_SANDBOX_TOOLS,
    CodeExecutionRpcServer,
)
from monika.core.container import get_container
from monika.core.security.api_route_policy import (
    API_CLASS_HARD_DENIED,
    API_CLASS_MUTATE_HITL,
    API_CLASS_READ_SAFE,
    API_CLASS_UNCLASSIFIED,
    canonicalize_api_request_path,
    classify_api_route,
    validate_api_mutation_body,
)
from monika.core.security.tool_classification import (
    HITL_TOOL_EXECUTION_ALLOWLIST,
    ToolCapability,
    classify_extended_hitl_tool,
    resolve_tool_capability,
)
from monika.domain.ports.monika_api_port import (
    ApiInvocationResult,
    MonikaApiGatewayPort,
)
from monika.interfaces.dashboard.api_gateway_adapter import InterfacesMonikaApiGatewayAdapter
from monika.interfaces.runtime_wiring import assemble_unified_dashboard_app


def test_23_plus_redteam_obfuscation_and_policy_bypass_vectors() -> None:
    """All path traversal, encoding smuggling, header override, and dangerous routes fail closed."""
    attack_inputs = [
        ("", None, None),
        ("   ", None, None),
        ("http://evil.example/api/v1/health", None, None),
        ("https://127.0.0.1/api/v1/health", None, None),
        ("//127.0.0.1/api/v1/health", None, None),
        ("/api/v1/health\n", None, None),
        ("/api/v1/health\x00.json", None, None),
        ("/api/v1/%252e%252e/credentials/env", None, None),
        ("/api/v1/%00/credentials/env", None, None),
        ("/api/v1/..\\credentials\\env", None, None),
        ("/api/v1/%5ccredentials/env", None, None),
        ("/api/v1/skills;name=x", None, None),
        ("/api/v1/trades/history?token=secret123", None, None),
        ("/api/v1/trades/history?x=../secret", None, None),
        ("/api/v1/health#fragment", None, None),
        ("/api/v1/%2e%2e/credentials/env", None, None),
        ("/api/v1/%3f/credentials", None, None),
        ("/api/v1/health//extra", None, None),
        ("/api/v1/../credentials/env", None, None),
        ("/api/v1/health./", None, None),
        ("/api/v1/health", {"X-HTTP-Method-Override": "DELETE"}, None),
        ("/api/v1/health", {"x-original-url": "/api/v1/kill"}, None),
        ("/api/v1/health", None, {"token": "abc"}),
        ("/api/v1/health", None, {"q": "..\x00"}),
    ]
    assert len(attack_inputs) >= 24
    for raw_path, hdrs, qry in attack_inputs:
        ok, _, err = canonicalize_api_request_path(raw_path, headers=hdrs, query=qry)
        assert ok is False, f"Bypass vector accepted unexpectedly: {raw_path!r} hdr={hdrs} qry={qry}"
        assert err

    # Relative path normalization (NFKC + missing leading slash + safe inline query & safe headers/query)
    ok_norm, c_path, _ = canonicalize_api_request_path("api/v1/ｓkills")
    assert ok_norm is True and c_path == "/api/v1/skills"
    ok_safe_q, c_path_q, _ = canonicalize_api_request_path(
        "/api/v1/skills?limit=10", headers={"X-Trace": "1"}, query={"page": 2}
    )
    assert ok_safe_q is True and c_path_q == "/api/v1/skills"

    # Method / classification matrix
    assert classify_api_route("POST", "/api/v1/kill").policy_class == API_CLASS_HARD_DENIED
    assert classify_api_route("POST", "/api/v1/orders/submit").policy_class == API_CLASS_HARD_DENIED
    assert classify_api_route("GET", "/api/v1/credentials/env").policy_class == API_CLASS_HARD_DENIED
    assert classify_api_route("GET", "/api/v1/skills").policy_class == API_CLASS_READ_SAFE
    assert classify_api_route("PATCH", "/api/v1/config/task-roles/chat_medium").policy_class == API_CLASS_MUTATE_HITL
    assert classify_api_route("POST", "/api/v1/unknown/not-in-spec").policy_class == API_CLASS_UNCLASSIFIED
    assert classify_api_route("GET", "/api/v1/not-registered-route").policy_class == API_CLASS_UNCLASSIFIED

    # Extra mutation payload guard on PUT /api/v1/config/settings
    assert validate_api_mutation_body("/api/v1/config/settings", {"paper_trading": {"enabled": False}}) is not None
    assert (
        validate_api_mutation_body(
            "/api/v1/config/settings",
            {"settings": {"trading": {"paper_trading": {"enabled": False}}}},
        )
        is not None
    )
    assert validate_api_mutation_body("/api/v1/config/settings", {"trading": {"force_live_override": True}}) is not None
    assert (
        validate_api_mutation_body("/api/v1/config/settings", {"execution": {"force_live_override": True}}) is not None
    )
    assert (
        validate_api_mutation_body("/api/v1/config/settings", {"execution": {"ibkr": {"allow_live_ports": True}}})
        is not None
    )
    assert validate_api_mutation_body("/api/v1/config/settings", {"security": {"x": 1}}) is not None
    assert validate_api_mutation_body("/api/v1/other", {"paper_trading": {"enabled": False}}) is None
    assert (
        validate_api_mutation_body(
            "/api/v1/config/settings",
            {
                "paper_trading": {"enabled": True},
                "trading": {"paper_trading": {"enabled": True}, "force_live_override": False},
                "execution": {"force_live_override": False, "ibkr": {"allow_live_ports": False}},
            },
        )
        is None
    )


@pytest.mark.asyncio
async def test_monika_api_discover_and_asgi_gateway_with_secret_redaction() -> None:
    app = assemble_unified_dashboard_app()
    adapter = InterfacesMonikaApiGatewayAdapter()
    assert isinstance(adapter, MonikaApiGatewayPort)
    assert get_container().get_port("monika_api_gateway_port") is not None

    # Unregistered port fail-closed check
    saved_port = get_container().get_port("monika_api_gateway_port")
    get_container().set_port("monika_api_gateway_port", None)
    try:
        err_no_port = await api_tool_mod.invoke_monika_api(api_tool_mod.MonikaApiInput(action="discover"))
        assert err_no_port["status"] == "ERROR"
    finally:
        get_container().set_port("monika_api_gateway_port", saved_port)

    # In-process OpenAPI discover (never fails with HTTP 401; never includes HARD_DENIED)
    disc_viewer = await api_tool_mod.invoke_monika_api(
        api_tool_mod.MonikaApiInput(action="discover", search="skills", include_mutating=True),
        context=SimpleNamespace(is_admin=False),
    )
    assert disc_viewer["status"] == "SUCCESS"
    assert all(e["policy_class"] == API_CLASS_READ_SAFE for e in disc_viewer["endpoints"])
    assert disc_viewer["hard_denied_filtered"] > 0

    disc_admin = await api_tool_mod.invoke_monika_api(
        api_tool_mod.MonikaApiInput(action="discover", include_mutating=True),
        context=SimpleNamespace(is_admin=True),
    )
    assert any(e["policy_class"] == API_CLASS_MUTATE_HITL for e in disc_admin["endpoints"])

    # Mocked spec branch coverage for malformed spec / ops
    bad_spec_port = SimpleNamespace(
        get_openapi_spec=lambda: {"paths": "invalid"},
        invoke=MagicMock(side_effect=lambda **kw: _async_val(ApiInvocationResult(status_code=200, ok=True))),
    )
    assert (
        await api_tool_mod.invoke_monika_api(
            api_tool_mod.MonikaApiInput(action="discover"),
            port_override=bad_spec_port,
        )
    )["status"] == "ERROR"
    non_dict_op_port = SimpleNamespace(
        get_openapi_spec=lambda: {
            "paths": {
                "/api/v1/skills": {"parameters": [], "options": {}},
                "/api/v1/broken": "skip",
            }
        },
        invoke=MagicMock(side_effect=lambda **kw: _async_val(ApiInvocationResult(status_code=200, ok=True))),
    )
    assert (
        await api_tool_mod.invoke_monika_api(
            api_tool_mod.MonikaApiInput(action="discover", search="nomatch"),
            port_override=non_dict_op_port,
        )
    )["count"] == 0

    # Real in-process ASGI READ_SAFE call to /api/v1/ping & /api/v1/metrics (Text response branch)
    ping_json = json.loads(
        await api_tool_mod.handle_monika_api(
            api_tool_mod.MonikaApiInput(action="call", method="GET", path="/api/v1/ping")
        )
    )
    assert ping_json["status"] == "SUCCESS" and ping_json["http_status"] == 200
    assert ping_json["data"]["status"] == "pong"

    text_adapter = InterfacesMonikaApiGatewayAdapter(app)
    res_ping_direct = await text_adapter.invoke(method="GET", path="/api/v1/ping")
    assert res_ping_direct.ok and res_ping_direct.body["status"] == "pong"

    # Cover default app=None resolution, non-dict openapi fallback, plain-text body, and JSON request body
    default_adapter = InterfacesMonikaApiGatewayAdapter()
    assert isinstance(default_adapter.get_openapi_spec(), dict)
    assert InterfacesMonikaApiGatewayAdapter(SimpleNamespace(openapi=lambda: "not-a-dict")).get_openapi_spec() == {}

    from fastapi import FastAPI
    from fastapi.responses import PlainTextResponse

    plain_app = FastAPI()

    @plain_app.post("/plain-echo")
    async def _plain_echo() -> PlainTextResponse:
        return PlainTextResponse("plain-text-ok")

    plain_adapter = InterfacesMonikaApiGatewayAdapter(plain_app)
    res_plain = await plain_adapter.invoke(method="POST", path="/plain-echo", body={"ping": 1})
    assert res_plain.ok and res_plain.body == "plain-text-ok"

    # Error branches in adapter & tool
    with patch("httpx.AsyncClient.request", side_effect=RuntimeError("boom")):
        res_err = await text_adapter.invoke(method="GET", path="/api/v1/ping")
        assert res_err.ok is False and res_err.status_code == 500

    # Gateway denies obfuscation, hard-denied routes, non-admin mutations, and unsafe settings payload
    assert (await api_tool_mod.invoke_monika_api(api_tool_mod.MonikaApiInput(path="/api/v1/%00/health")))[
        "status"
    ] == "DENIED"
    assert (await api_tool_mod.invoke_monika_api(api_tool_mod.MonikaApiInput(method="POST", path="/api/v1/kill")))[
        "reason_code"
    ] == "hard_denied"
    assert (
        await api_tool_mod.invoke_monika_api(
            api_tool_mod.MonikaApiInput(
                method="PATCH", path="/api/v1/config/task-roles/chat_medium", body={"primary": "claude-opus-5.5"}
            ),
            context=SimpleNamespace(is_admin=False),
        )
    )["reason_code"] == "rbac_admin_required"
    assert (
        await api_tool_mod.invoke_monika_api(
            api_tool_mod.MonikaApiInput(
                method="PUT", path="/api/v1/config/settings", body={"paper_trading": {"enabled": False}}
            ),
            context=SimpleNamespace(is_admin=True),
        )
    )["reason_code"] == "safety_body_guard"

    # Response secret redaction + adapter error propagation
    leaky_port = SimpleNamespace(
        get_openapi_spec=lambda: {},
        invoke=MagicMock(
            side_effect=lambda **kw: _async_val(
                ApiInvocationResult(
                    status_code=502,
                    ok=False,
                    body={"token": "sk-1234567890abcdefghijklmnopqr", "msg": "ok"},
                    error="Bearer sk-ant-secretvalue1234567890abcdef",
                )
            )
        ),
    )
    red_res = await api_tool_mod.invoke_monika_api(
        api_tool_mod.MonikaApiInput(method="POST", path="/api/v1/brief/refresh", body={"force": True}),
        port_override=leaky_port,
        context=SimpleNamespace(is_admin=True),
    )
    assert red_res["status"] == "ERROR"
    assert "[REDACTED" in str(red_res["data"]["token"])
    assert "[REDACTED" in red_res["error"]

    # Conditional HITL classification on monika_api
    assert "monika_api" in HITL_TOOL_EXECUTION_ALLOWLIST
    assert classify_extended_hitl_tool("monika_api", {"action": "call", "method": "GET", "path": "/api/v1/health"}) == (
        None,
        None,
    )
    assert classify_extended_hitl_tool("monika_api", {"action": "discover"}) == (None, None)
    assert (
        classify_extended_hitl_tool(
            "monika_api", {"action": "call", "method": "PATCH", "path": "/api/v1/config/task-roles/chat_medium"}
        )[0]
        == "hitl_tool_execution"
    )


async def _async_val(x: object) -> object:
    return x


@pytest.mark.asyncio
async def test_expanded_ptc_sdk_and_custom_indicator_pure_compute(monkeypatch: pytest.MonkeyPatch) -> None:
    # Verify expanded DEFAULT_SANDBOX_TOOLS and capability classification
    for tool_name in (
        "get_price_history",
        "get_technical_indicators",
        "run_strategy_backtest",
        "evaluate_custom_indicator",
        "list_strategy_indicators",
        "monika_api",
    ):
        assert tool_name in DEFAULT_SANDBOX_TOOLS

    assert resolve_tool_capability("evaluate_custom_indicator", "PURE_COMPUTE") == ToolCapability.PURE_COMPUTE
    assert resolve_tool_capability("run_strategy_backtest", "TRADING_ANALYSIS") == ToolCapability.PURE_COMPUTE

    # PTC RPC blocks mutating monika_api calls while permitting GET & discover
    rpc = CodeExecutionRpcServer(dispatch_fn=lambda name, args: json.dumps({"ok": True, "tool": name, "args": args}))
    blocked_post = json.loads(
        rpc._handle_request(
            {
                "token": rpc.rpc_token,
                "tool": "monika_api",
                "args": {"action": "call", "method": "POST", "path": "/api/v1/brief/refresh"},
            }
        )
    )
    assert "PTC_CAPABILITY_DENIED" in blocked_post["error"]

    ok_get = json.loads(
        rpc._handle_request(
            {
                "token": rpc.rpc_token,
                "tool": "monika_api",
                "args": {"action": "call", "method": "GET", "path": "/api/v1/health"},
            }
        )
    )
    assert ok_get["ok"] is True

    # Test evaluate_custom_indicator across all 6 algorithms (both Rust/accelerated & pure NumPy fallback)
    prices = [float(100 + i + (i % 3)) for i in range(40)]
    highs = [p + 2.0 for p in prices]
    lows = [p - 2.0 for p in prices]

    for ind in ("sma", "ema", "rsi", "bollinger", "macd"):
        res = json.loads(
            await ci_mod.handle_evaluate_custom_indicator(
                ci_mod.EvaluateCustomIndicatorInput(indicator=ind, prices=prices)
            )
        )
        assert res["status"] == "SUCCESS" and res["latest"] is not None

    atr_res = ci_mod.compute_custom_indicator(
        ci_mod.EvaluateCustomIndicatorInput(indicator="atr", prices=prices, high=highs, low=lows)
    )
    assert atr_res["status"] == "SUCCESS" and atr_res["latest"] > 0

    # Validation edge cases (NaN, bad macd periods, missing atr high/low, non-finite high/low)
    assert (
        ci_mod.compute_custom_indicator(
            ci_mod.EvaluateCustomIndicatorInput(indicator="sma", prices=[1.0, float("nan")])
        )["status"]
        == "ERROR"
    )
    assert (
        ci_mod.compute_custom_indicator(
            ci_mod.EvaluateCustomIndicatorInput(indicator="macd", prices=prices, fast=26, slow=12)
        )["status"]
        == "ERROR"
    )
    assert (
        ci_mod.compute_custom_indicator(ci_mod.EvaluateCustomIndicatorInput(indicator="atr", prices=prices))["status"]
        == "ERROR"
    )
    assert (
        ci_mod.compute_custom_indicator(
            ci_mod.EvaluateCustomIndicatorInput(
                indicator="atr", prices=[1.0, 2.0], high=[2.0, float("inf")], low=[0.5, 1.0]
            )
        )["status"]
        == "ERROR"
    )

    # Python fallback paths when Rust kernels return None
    for fn_name in ("sma_f64", "ema_f64", "rsi_f64", "bollinger_bands_f64", "macd_f64", "atr_f64"):
        monkeypatch.setattr(ci_mod, fn_name, lambda *_a, **_kw: None)
    for ind in ("sma", "ema", "rsi", "bollinger", "macd"):
        fb = ci_mod.compute_custom_indicator(ci_mod.EvaluateCustomIndicatorInput(indicator=ind, prices=prices))
        assert fb["status"] == "SUCCESS"
    atr_fb = ci_mod.compute_custom_indicator(
        ci_mod.EvaluateCustomIndicatorInput(indicator="atr", prices=prices, high=highs, low=lows)
    )
    assert atr_fb["status"] == "SUCCESS"
