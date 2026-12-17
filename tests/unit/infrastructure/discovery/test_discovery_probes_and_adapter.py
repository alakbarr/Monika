"""Comprehensive tests covering 100% of discovery probes, SSRF HTTP transport, runner, & port adapter."""

from __future__ import annotations

import asyncio
from decimal import Decimal
import json
from pathlib import Path
from typing import Any, Optional

from aiohttp import web
import pytest

from monika.core.models.resolver import DEFAULT_SAFE_CAPABILITIES, ResolvedModelRoute, resolve_route
from monika.core.models.schema import (
    CapabilitiesSpec,
    DiscoveryConfigSpec,
    ModelCatalogDocument,
    ModelSpec,
    ProviderSpec,
)
from monika.core.models.store import ModelCatalogStore
from monika.core.security import ssrf_guard
from monika.domain.ports.model_discovery_port import DiscoveredModelRecord, ModelDiscoveryPort
from monika.infrastructure.adapters.model_discovery_adapter import InfrastructureModelDiscoveryAdapter
from monika.infrastructure.discovery import (
    ProbeHttpResponse,
    probe_anthropic_models,
    probe_antigravity_models,
    probe_google_gemini_models,
    probe_ollama_models,
    probe_openai_compat_models,
    probe_opencode_models,
    probe_openrouter_models,
    resolve_credential,
    run_provider_discovery,
    safe_http_get_json,
    safe_http_request_json,
    smoke_probe_model,
)
from monika.infrastructure.discovery.base import _is_declared_local_target, resolve_probe_endpoint
from monika.infrastructure.discovery.harness_probes import (
    _build_opencode_entry,
    _clamp_limit,
    _parse_opencode_cli_output,
)
from monika.infrastructure.discovery.http_probes import _clamp_int, _decimal_per_token_to_1m


@pytest.mark.asyncio
async def test_safe_http_transport_ssrf_redirects_limits_and_redaction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("DEMO_SECRET_API_KEY", raising=False)
    monkeypatch.setenv("DEMO_ALT_API_KEY", "sk-secret-abc123")
    assert resolve_credential(None, ()) is None
    assert resolve_credential("DEMO_SECRET_API_KEY", ("DEMO_ALT_API_KEY", "DEMO_ALT_API_KEY")) == "sk-secret-abc123"
    assert _is_declared_local_target("http://127.0.0.1:11434/v1") is True
    assert _is_declared_local_target("http://:80/v1") is False

    prov_empty = ProviderSpec(id="p0", display_name="P0", discovery=DiscoveryConfigSpec(enabled=False))
    assert resolve_probe_endpoint(prov_empty, "models") is None
    prov_ep = ProviderSpec(
        id="p1",
        display_name="P1",
        base_url="https://api.example.com/v1",
    )
    assert resolve_probe_endpoint(prov_ep, "models") == "https://api.example.com/v1/models"
    prov_explicit = ProviderSpec(
        id="p2",
        display_name="P2",
        discovery=DiscoveryConfigSpec(models_endpoint="https://custom.example.com/list"),
    )
    assert resolve_probe_endpoint(prov_explicit, "models") == "https://custom.example.com/list"

    async def _handle_ok(_req: web.Request) -> web.Response:
        return web.json_response({"ok": True})

    async def _handle_empty(_req: web.Request) -> web.Response:
        return web.Response(status=204, body=b"")

    async def _handle_text(_req: web.Request) -> web.Response:
        return web.Response(status=500, text="upstream failed sk-secret")

    async def _handle_redirect(_req: web.Request) -> web.Response:
        return web.Response(status=302, headers={"Location": "http://169.254.169.254/latest"})

    async def _handle_huge(_req: web.Request) -> web.Response:
        return web.Response(status=200, text="x" * 2048)

    async def _handle_slow(_req: web.Request) -> web.Response:
        await asyncio.sleep(1.5)
        return web.json_response({"late": True})

    app = web.Application()
    app.router.add_get("/ok", _handle_ok)
    app.router.add_get("/empty", _handle_empty)
    app.router.add_get("/text", _handle_text)
    app.router.add_get("/redirect", _handle_redirect)
    app.router.add_get("/huge", _handle_huge)
    app.router.add_get("/slow", _handle_slow)

    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = int(runner.addresses[0][1])
    base = f"http://127.0.0.1:{port}"
    try:
        r_ok = await safe_http_get_json(f"{base}/ok", allow_local_endpoint=True, timeout=5.0)
        assert r_ok.status == 200 and r_ok.payload == {"ok": True} and r_ok.error is None

        r_empty = await safe_http_get_json(f"{base}/empty", allow_local_endpoint=True, timeout=5.0)
        assert r_empty.status == 204 and r_empty.payload == {}

        r_txt = await safe_http_get_json(f"{base}/text", allow_local_endpoint=True, timeout=5.0)
        assert (
            r_txt.status == 500
            and r_txt.payload == {"_raw_text": "upstream failed sk-secret"}
            and r_txt.error == "HTTP 500"
        )

        r_redir = await safe_http_get_json(f"{base}/redirect", allow_local_endpoint=True, timeout=5.0)
        assert r_redir.status == 302 and "redirect" in (r_redir.error or "").lower()

        r_huge = await safe_http_request_json(
            "GET", f"{base}/huge", allow_local_endpoint=True, timeout=5.0, max_bytes=256
        )
        assert r_huge.status == 200 and "exceeded" in (r_huge.error or "").lower()

        r_slow = await safe_http_get_json(f"{base}/slow", allow_local_endpoint=True, timeout=0.1)
        assert r_slow.status == 0 and r_slow.error is not None

        # CancelledError must propagate cleanly (never swallowed)
        slow_task = asyncio.create_task(safe_http_get_json(f"{base}/slow", allow_local_endpoint=True, timeout=5.0))
        await asyncio.sleep(0.03)
        slow_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await slow_task

        # SSRF blocks local target when allow_local_endpoint=False
        r_ssrf = await safe_http_get_json(f"{base}/ok", allow_local_endpoint=False, timeout=5.0)
        assert r_ssrf.status == 0 and r_ssrf.error is not None

        # Public HTTPS checks async_validate_request_url
        async def _reject_dns(_url: str, allowed_ports: Any = None) -> str:
            raise ssrf_guard.SSRFViolationError("blocked dns")

        monkeypatch.setattr("monika.infrastructure.discovery.base.async_validate_request_url", _reject_dns)
        r_dns = await safe_http_get_json("https://api.openai.com/v1/models", allow_local_endpoint=True)
        assert r_dns.status == 0 and "blocked dns" in (r_dns.error or "")

        async def _allow_dns(url: str, allowed_ports: Any = None) -> str:
            return url

        monkeypatch.setattr("monika.infrastructure.discovery.base.async_validate_request_url", _allow_dns)
        r_pub_err = await safe_http_get_json("https://nonexistent.invalid/v1/models", allow_local_endpoint=False)
        assert r_pub_err.status == 0
    finally:
        await runner.cleanup()


@pytest.mark.asyncio
async def test_http_probes_all_five_protocols_and_edge_cases(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _clamp_int(True, 10, minimum=1, maximum=100) == 10
    assert _clamp_int("bad", 10, minimum=1, maximum=100) == 10
    assert _clamp_int(-5, 10, minimum=1, maximum=100) == 10
    assert _clamp_int([], 10, minimum=1, maximum=100) == 10
    assert _clamp_int("200", 10, minimum=1, maximum=100) == 100

    assert _decimal_per_token_to_1m(None) == (False, 0.0)
    assert _decimal_per_token_to_1m("") == (False, 0.0)
    assert _decimal_per_token_to_1m("3e-7") == (False, pytest.approx(0.3))
    assert _decimal_per_token_to_1m("-1") == (True, 0.0)
    with pytest.raises(ValueError):
        _decimal_per_token_to_1m("badnum")
    with pytest.raises(ValueError):
        _decimal_per_token_to_1m("NaN")

    # 1. OpenRouter: scientific notation, -1 sentinel, :free, isolated NaN, invalid payloads
    or_prov = ProviderSpec(
        id="openrouter",
        display_name="OpenRouter",
        kind="router",
        base_url="https://openrouter.ai/api/v1",
        api_key_env="OPENROUTER_API_KEY",
    )
    monkeypatch.setenv("OPENROUTER_API_KEY", "or-key-test")

    async def _or_fetcher(_u: str, _h: dict[str, str], _l: bool, _t: float) -> ProbeHttpResponse:
        return ProbeHttpResponse(
            status=200,
            payload={
                "data": [
                    "not-a-dict",
                    {"id": ""},
                    {
                        "id": "google/gemini-4-flash",
                        "name": "Gemini 4 Flash",
                        "context_length": 1000000,
                        "top_provider": {"max_completion_tokens": 65536},
                        "architecture": {"input_modalities": ["text", "image"]},
                        "supported_parameters": ["tools", "reasoning", "structured_outputs"],
                        "pricing": {"prompt": "3e-7", "completion": "2.5e-6", "input_cache_read": "1e-7"},
                    },
                    {
                        "id": "openrouter/auto",
                        "pricing": {"prompt": "-1", "completion": "-1"},
                    },
                    {
                        "id": "bad/nan-price",
                        "pricing": {"prompt": "NaN", "completion": "0"},
                    },
                    {
                        "id": "meta-llama/llama-3.3:free",
                        "pricing": {"prompt": "0", "completion": "0"},
                    },
                ]
            },
        )

    res_or = await probe_openrouter_models(or_prov, fetcher=_or_fetcher)
    assert res_or.status == "ok" and len(res_or.models) == 4
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    assert (await probe_openrouter_models(or_prov, fetcher=_or_fetcher)).status == "ok"
    by_id = {m.id: m for m in res_or.models}
    assert by_id["google/gemini-4-flash"].input_per_1m == pytest.approx(0.3)
    assert by_id["google/gemini-4-flash"].supports_vision is True
    assert by_id["openrouter/auto"].is_free is False
    assert by_id["bad/nan-price"].input_per_1m == 0.0 and by_id["bad/nan-price"].is_free is False
    assert by_id["meta-llama/llama-3.3:free"].is_free is True

    async def _err_fetcher(_u: str, _h: dict[str, str], _l: bool, _t: float) -> ProbeHttpResponse:
        return ProbeHttpResponse(status=0, payload=None, error="conn refused")

    assert (await probe_openrouter_models(or_prov, fetcher=_err_fetcher)).status == "offline"
    assert (
        await probe_openrouter_models(ProviderSpec(id="openrouter", display_name="OR"), fetcher=_err_fetcher)
    ).status == "skipped"

    async def _bad_data_fetcher(_u: str, _h: dict[str, str], _l: bool, _t: float) -> ProbeHttpResponse:
        return ProbeHttpResponse(status=200, payload={"data": "oops"})

    assert (await probe_openrouter_models(or_prov, fetcher=_bad_data_fetcher)).error == "missing_data_list"

    # 2. Gemini
    gem_prov = ProviderSpec(
        id="gemini",
        display_name="Gemini",
        protocol="google_gemini",
        base_url="https://generativelanguage.googleapis.com/v1beta",
        api_key_env="GEMINI_API_KEY",
    )
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    assert (await probe_google_gemini_models(gem_prov)).status == "skipped"
    monkeypatch.setenv("GEMINI_API_KEY", "AIzaFakeKey12345")
    captured_hdrs: dict[str, str] = {}

    async def _gem_fetcher(url: str, headers: dict[str, str], _l: bool, _t: float) -> ProbeHttpResponse:
        captured_hdrs.update(headers)
        assert "AIza" not in url
        return ProbeHttpResponse(
            status=200,
            payload={
                "models": [
                    "bad",
                    {"name": ""},
                    {"name": "models/legacy-aqa", "supportedGenerationMethods": ["generateAnswer"]},
                    {
                        "name": "models/gemini-2.5-flash",
                        "displayName": "Gemini 2.5 Flash",
                        "supportedGenerationMethods": ["generateContent"],
                        "inputTokenLimit": 1048576,
                        "outputTokenLimit": 65536,
                    },
                    {"name": "models/gemini-embedding-2", "supportedGenerationMethods": ["embedContent"]},
                ]
            },
        )

    res_gem = await probe_google_gemini_models(gem_prov, fetcher=_gem_fetcher)
    assert res_gem.status == "ok" and captured_hdrs["x-goog-api-key"] == "AIzaFakeKey12345"
    assert {m.id for m in res_gem.models} == {"gemini-2.5-flash", "gemini-embedding-2"}
    assert (await probe_google_gemini_models(gem_prov, fetcher=_err_fetcher)).status == "offline"
    assert (await probe_google_gemini_models(gem_prov, fetcher=_bad_data_fetcher)).error == "missing_models_list"

    # 3. Anthropic
    ant_prov = ProviderSpec(
        id="anthropic",
        display_name="Anthropic",
        protocol="anthropic_messages",
        base_url="https://api.anthropic.com",
        api_key_env="ANTHROPIC_API_KEY",
    )
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    assert (await probe_anthropic_models(ant_prov)).status == "skipped"
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")

    async def _ant_fetcher(_u: str, headers: dict[str, str], _l: bool, _t: float) -> ProbeHttpResponse:
        assert headers["anthropic-version"] == "2023-06-01"
        return ProbeHttpResponse(
            status=200,
            payload={"data": ["x", {"id": ""}, {"id": "claude-sonnet-4-6", "display_name": "Sonnet 4.6"}]},
        )

    res_ant = await probe_anthropic_models(ant_prov, fetcher=_ant_fetcher)
    assert res_ant.status == "ok" and res_ant.models[0].supports_reasoning is True
    assert (await probe_anthropic_models(ant_prov, fetcher=_err_fetcher)).status == "offline"
    assert (await probe_anthropic_models(ant_prov, fetcher=_bad_data_fetcher)).error == "missing_data_list"

    # 4. OpenAI-compatible (cloud, keyless ninerouter, local, errors)
    oai_prov = ProviderSpec(
        id="openai",
        display_name="OpenAI",
        base_url="https://api.openai.com/v1",
        api_key_env="OPENAI_API_KEY",
    )

    async def _nr_list_fetcher(_u: str, _h: dict[str, str], _l: bool, _t: float) -> ProbeHttpResponse:
        return ProbeHttpResponse(status=200, payload=["skip", {"id": ""}, {"id": "kr/claude-sonnet-4.5"}])

    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    assert (await probe_openai_compat_models(oai_prov)).status == "skipped"
    monkeypatch.setenv("OPENAI_API_KEY", "sk-oai-live")
    assert (await probe_openai_compat_models(oai_prov, fetcher=_nr_list_fetcher)).status == "ok"
    custom_router = ProviderSpec(
        id="custom_r",
        display_name="Custom Router",
        kind="router",
        auth_mode="none",
        base_url="https://router.example.com/v1",
    )
    assert (await probe_openai_compat_models(custom_router, fetcher=_nr_list_fetcher)).models[0].id == (
        "custom_r/kr/claude-sonnet-4.5"
    )
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    assert (
        await probe_openai_compat_models(ProviderSpec(id="x", display_name="X", auth_mode="none"))
    ).status == "skipped"

    nr_prov = ProviderSpec(
        id="ninerouter",
        display_name="9Router",
        kind="router",
        auth_mode="none",
        allow_local_endpoint=True,
        base_url="http://127.0.0.1:20128/v1",
    )

    res_nr = await probe_openai_compat_models(nr_prov, fetcher=_nr_list_fetcher)
    assert res_nr.status == "ok" and res_nr.models[0].id == "kr/claude-sonnet-4.5"

    local_oai = ProviderSpec(
        id="vllm",
        display_name="vLLM",
        kind="local",
        auth_mode="none",
        allow_local_endpoint=True,
        base_url="http://127.0.0.1:8005/v1",
    )
    assert (await probe_openai_compat_models(local_oai, fetcher=_err_fetcher)).status == "offline"

    async def _bad_str_fetcher(_u: str, _h: dict[str, str], _l: bool, _t: float) -> ProbeHttpResponse:
        return ProbeHttpResponse(status=200, payload="bad")

    assert (await probe_openai_compat_models(nr_prov, fetcher=_bad_str_fetcher)).error == "invalid_payload"
    assert (await probe_openai_compat_models(nr_prov, fetcher=_bad_data_fetcher)).error == "missing_data_list"

    # 5. Ollama
    ol_prov = ProviderSpec(
        id="ollama",
        display_name="Ollama",
        kind="local",
        auth_mode="none",
        allow_local_endpoint=True,
        base_url="http://192.168.1.50:11434/v1",
    )

    async def _ol_fetcher(url: str, _h: dict[str, str], _l: bool, _t: float) -> ProbeHttpResponse:
        assert url == "http://192.168.1.50:11434/api/tags"
        return ProbeHttpResponse(
            status=200,
            payload={
                "models": [
                    "skip",
                    {"name": ""},
                    {"name": "qwen2.5-vl:7b", "details": {"families": ["clip"]}},
                ]
            },
        )

    res_ol = await probe_ollama_models(ol_prov, fetcher=_ol_fetcher)
    assert res_ol.status == "ok" and res_ol.models[0].supports_vision is True and res_ol.models[0].is_free is True
    ol_explicit = ProviderSpec(
        id="ollama",
        display_name="Ollama",
        kind="local",
        auth_mode="none",
        allow_local_endpoint=True,
        discovery=DiscoveryConfigSpec(models_endpoint="http://192.168.1.50:11434/api/tags"),
    )
    assert (await probe_ollama_models(ol_explicit, fetcher=_ol_fetcher)).status == "ok"
    assert (await probe_ollama_models(ol_prov, fetcher=_err_fetcher)).status == "offline"
    assert (await probe_ollama_models(ol_prov, fetcher=_bad_data_fetcher)).error == "missing_models_list"


@pytest.mark.asyncio
async def test_harness_probes_runner_smoke_and_adapter(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert _clamp_limit(True, 100, minimum=10, maximum=200) == 100
    assert _clamp_limit("bad", 100, minimum=10, maximum=200) == 100
    assert _clamp_limit(0, 100, minimum=10, maximum=200) == 100
    assert _clamp_limit([], 100, minimum=10, maximum=200) == 100

    oc_prov = ProviderSpec(
        id="opencode",
        display_name="OpenCode",
        kind="harness",
        protocol="opencode_harness",
        plan="free",
        zdr_only=True,
        api_key_env="OPENCODE_API_KEY",
    )
    from monika.infrastructure.discovery.harness_probes import _build_opencode_entry, _extract_opencode_http_entries

    assert _extract_opencode_http_entries(oc_prov, {"data": [{"id": "opencode/d1"}]})[0].wire_model == "d1"
    assert _extract_opencode_http_entries(oc_prov, {"models": {"bad": "skip"}}) == []
    assert _extract_opencode_http_entries(oc_prov, {"unknown": 1}) == []
    assert _extract_opencode_http_entries(oc_prov, "invalid") == []
    assert _parse_opencode_cli_output(oc_prov, "") == []
    assert _parse_opencode_cli_output(oc_prov, "{not valid json\njunk line")[0].wire_model == "junk"
    assert _build_opencode_entry(oc_prov, "m1", source_kind="test", is_free_override=True).is_free is True

    # OpenCode 3-source merge: HTTP + CLI + ACP
    monkeypatch.setenv("OPENCODE_API_KEY", "oc-secret")
    fake_bin = tmp_path / "opencode"
    fake_bin.write_text("#!/bin/sh\n", encoding="utf-8")
    monkeypatch.setattr(
        "monika.infrastructure.discovery.harness_probes.find_opencode_binary", lambda _p=None: str(fake_bin)
    )

    async def _oc_http(_u: str, _h: dict[str, str], _l: bool, _t: float) -> ProbeHttpResponse:
        return ProbeHttpResponse(
            status=200,
            payload={
                "models": {
                    "": {},
                    "gpt-5-nano": {
                        "name": "GPT 5 Nano",
                        "limit": {"context": 400000, "output": 32768},
                        "cost": {"input": 0, "output": 0},
                    },
                }
            },
        )

    async def _oc_cli(_cmd: list[str], _env: dict[str, str], _t: float) -> tuple[int, str, str]:
        txt = (
            "opencode/claude-opus-4.8\n"
            "  context: 200000\n"
            "  output: 16384\n\n"
            "  orphan indented line\n"
            "opencode/minimax-m2.5-free\n"
        )
        return 0, txt, ""

    async def _oc_acp(_prov: ProviderSpec, _t: float) -> list[Any]:
        return [{"value": "opencode/jev-1.15"}, "  "]

    res_oc = await probe_opencode_models(oc_prov, fetcher=_oc_http, cli_runner=_oc_cli, acp_lister=_oc_acp)
    assert res_oc.status == "ok" and set(res_oc.sources_used) == {"opencode_http", "opencode_cli", "opencode_acp"}
    by_wire = {m.wire_model: m for m in res_oc.models}
    assert by_wire["jev-1.15"].wire_dialect == "systemone"
    assert by_wire["gpt-5-nano"].context_window == 400000

    # OpenCode HTTP list shape + CLI JSON + error branches
    async def _oc_http_list(_u: str, _h: dict[str, str], _l: bool, _t: float) -> ProbeHttpResponse:
        return ProbeHttpResponse(status=200, payload=[{"id": "opencode/big-pickle", "is_free": False, "zdr": True}])

    async def _oc_cli_json(_cmd: list[str], _env: dict[str, str], _t: float) -> tuple[int, str, str]:
        return 0, json.dumps({"models": [{"id": "big-pickle"}, {"id": "grok-4"}]}), ""

    res_oc_list = await probe_opencode_models(oc_prov, fetcher=_oc_http_list, cli_runner=_oc_cli_json)
    assert res_oc_list.status == "ok" and any(m.wire_model == "grok-4" for m in res_oc_list.models)

    async def _http_fail(_u: str, _h: dict[str, str], _l: bool, _t: float) -> ProbeHttpResponse:
        return ProbeHttpResponse(status=502, payload=None, error="bad gw")

    async def _cli_fail(_cmd: list[str], _env: dict[str, str], _t: float) -> tuple[int, str, str]:
        return 2, "", "cli failed"

    async def _acp_boom(_prov: ProviderSpec, _t: float) -> list[Any]:
        raise RuntimeError("acp failed")

    res_oc_fail = await probe_opencode_models(oc_prov, fetcher=_http_fail, cli_runner=_cli_fail, acp_lister=_acp_boom)
    assert res_oc_fail.status == "error"

    import sys

    from monika.infrastructure.discovery.harness_probes import _default_cli_runner

    rc_def, out_def, _err_def = await _default_cli_runner([sys.executable, "-c", "print('opencode-smoke-ok')"], {}, 5.0)
    assert rc_def == 0 and "opencode-smoke-ok" in out_def

    async def _cli_oserr(_cmd: list[str], _env: dict[str, str], _t: float) -> tuple[int, str, str]:
        raise OSError("spawn blocked")

    monkeypatch.setattr(
        "monika.infrastructure.discovery.harness_probes.find_opencode_binary", lambda _p=None: str(fake_bin)
    )
    assert (await probe_opencode_models(oc_prov, fetcher=_http_fail, cli_runner=_cli_oserr)).status == "error"
    monkeypatch.setattr("monika.infrastructure.discovery.harness_probes.find_opencode_binary", lambda _p=None: None)
    assert (await probe_opencode_models(oc_prov, fetcher=_http_fail, include_cli=True)).status == "offline"

    # Antigravity offline-safe + multi-profile bridge probe
    ag_prov = ProviderSpec(
        id="antigravity",
        display_name="Antigravity",
        kind="harness",
        protocol="antigravity_acp",
        auth_mode="oauth_bridge",
        allow_local_endpoint=True,
        base_url="http://127.0.0.1:8877/v1",
        profiles={
            "default": {"auth_method": "oauth-personal", "enabled": True},
            "work": {"auth_method": "gemini-api-key", "enabled": True},
        },
    )
    assert (await probe_antigravity_models(ag_prov, fetcher=_http_fail)).status == "offline"

    async def _ag_live(url: str, _h: dict[str, str], _l: bool, _t: float) -> ProbeHttpResponse:
        if "profile=work" in url:
            return ProbeHttpResponse(status=200, payload={"data": "not-list"})
        return ProbeHttpResponse(status=200, payload={"data": ["skip", {"id": ""}, {"id": "gemini-3.5-pro"}]})

    monkeypatch.setattr("monika.infrastructure.auth.antigravity_bridge.get_antigravity_bridge_token", lambda: "tok-123")
    res_ag = await probe_antigravity_models(ag_prov, fetcher=_ag_live)
    assert res_ag.status == "ok" and res_ag.models[0].id == "gemini-3.5-pro"

    ag_bare = ProviderSpec(
        id="antigravity",
        display_name="Antigravity",
        protocol="antigravity_acp",
        allow_local_endpoint=True,
        discovery=DiscoveryConfigSpec(models_endpoint="http://127.0.0.1:8877/v1/models"),
    )
    assert (await probe_antigravity_models(ag_bare, fetcher=_ag_live)).status == "ok"

    # Additional OpenCode edge branches (no API key, empty HTTP, None payload, empty CLI, empty ACP, CancelledError)
    monkeypatch.delenv("OPENCODE_API_KEY", raising=False)
    monkeypatch.setattr(
        "monika.infrastructure.discovery.harness_probes.find_opencode_binary", lambda _p=None: str(fake_bin)
    )

    async def _oc_empty_http(_u: str, _h: dict[str, str], _l: bool, _t: float) -> ProbeHttpResponse:
        return ProbeHttpResponse(status=200, payload={"data": []})

    async def _oc_none_http(_u: str, _h: dict[str, str], _l: bool, _t: float) -> ProbeHttpResponse:
        return ProbeHttpResponse(status=200, payload=None)

    async def _oc_empty_cli(_cmd: list[str], _env: dict[str, str], _t: float) -> tuple[int, str, str]:
        return 0, "", ""

    async def _oc_empty_acp(_prov: ProviderSpec, _t: float) -> list[Any]:
        return []

    assert (
        await probe_opencode_models(oc_prov, fetcher=_oc_empty_http, cli_runner=_oc_empty_cli, acp_lister=_oc_empty_acp)
    ).status == "offline"
    assert (await probe_opencode_models(oc_prov, fetcher=_oc_none_http, include_cli=False)).status == "offline"

    async def _cli_cancel(_cmd: list[str], _env: dict[str, str], _t: float) -> tuple[int, str, str]:
        raise asyncio.CancelledError()

    with pytest.raises(asyncio.CancelledError):
        await probe_opencode_models(oc_prov, fetcher=_oc_empty_http, cli_runner=_cli_cancel)

    async def _acp_cancel(_prov: ProviderSpec, _t: float) -> list[Any]:
        raise asyncio.CancelledError()

    with pytest.raises(asyncio.CancelledError):
        await probe_opencode_models(oc_prov, fetcher=_oc_empty_http, include_cli=False, acp_lister=_acp_cancel)

    # Runner dispatch + smoke probes + InfrastructureModelDiscoveryAdapter
    or_prov = ProviderSpec(
        id="openrouter",
        display_name="OpenRouter",
        kind="router",
        base_url="https://openrouter.ai/api/v1",
        api_key_env="OPENROUTER_API_KEY",
    )
    gem_prov = ProviderSpec(
        id="gemini",
        display_name="Gemini",
        protocol="google_gemini",
        base_url="https://generativelanguage.googleapis.com/v1beta",
        api_key_env="GEMINI_API_KEY",
    )
    ant_prov = ProviderSpec(
        id="anthropic",
        display_name="Anthropic",
        protocol="anthropic_messages",
        base_url="https://api.anthropic.com",
        api_key_env="ANTHROPIC_API_KEY",
    )
    ol_prov = ProviderSpec(
        id="ollama",
        display_name="Ollama",
        kind="local",
        auth_mode="none",
        allow_local_endpoint=True,
        base_url="http://192.168.1.50:11434/v1",
    )
    nr_prov = ProviderSpec(
        id="ninerouter",
        display_name="9Router",
        kind="router",
        auth_mode="none",
        allow_local_endpoint=True,
        base_url="http://127.0.0.1:20128/v1",
    )

    async def _or_fetcher(_u: str, _h: dict[str, str], _l: bool, _t: float) -> ProbeHttpResponse:
        return ProbeHttpResponse(
            status=200,
            payload={"data": [{"id": "google/gemini-4-flash", "pricing": {"prompt": "3e-7", "completion": "2e-6"}}]},
        )

    async def _gem_fetcher(_u: str, _h: dict[str, str], _l: bool, _t: float) -> ProbeHttpResponse:
        return ProbeHttpResponse(
            status=200,
            payload={
                "models": [{"name": "models/gemini-2.5-flash", "supportedGenerationMethods": ["generateContent"]}]
            },
        )

    async def _ant_fetcher(_u: str, _h: dict[str, str], _l: bool, _t: float) -> ProbeHttpResponse:
        return ProbeHttpResponse(status=200, payload={"data": [{"id": "claude-sonnet-4-6"}]})

    async def _ol_fetcher(_u: str, _h: dict[str, str], _l: bool, _t: float) -> ProbeHttpResponse:
        return ProbeHttpResponse(status=200, payload={"models": [{"name": "qwen2.5:7b"}]})

    async def _nr_list_fetcher(_u: str, _h: dict[str, str], _l: bool, _t: float) -> ProbeHttpResponse:
        return ProbeHttpResponse(status=200, payload={"data": [{"id": "kr/claude-sonnet-4.5"}]})

    monkeypatch.setenv("GEMINI_API_KEY", "AIzaFakeKeyRunner")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-runner")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-oai-runner")
    monkeypatch.setenv("OPENROUTER_API_KEY", "or-runner-test")

    doc = ModelCatalogDocument(
        providers={
            "openrouter": or_prov,
            "gemini": gem_prov,
            "anthropic": ant_prov,
            "opencode": oc_prov,
            "antigravity": ag_prov,
            "ollama": ol_prov,
            "openai": ProviderSpec(
                id="openai",
                display_name="OpenAI",
                base_url="https://api.openai.com/v1",
                api_key_env="OPENAI_API_KEY",
            ),
            "none_prov": ProviderSpec(id="none_prov", display_name="NoDisc", enabled=False),
        },
        models={
            "google/gemini-4-flash": ModelSpec(
                id="google/gemini-4-flash",
                provider="openrouter",
                wire_model="google/gemini-4-flash",
                protocol="openai_responses",
            ),
            "gemini-embed": ModelSpec(
                id="gemini-embed",
                provider="openai",
                wire_model="text-embedding-3-small",
                capabilities=CapabilitiesSpec(model_class="embedding", supports_tool_calling=False),
            ),
            "claude-sonnet-4-6": ModelSpec(
                id="claude-sonnet-4-6", provider="anthropic", wire_model="claude-sonnet-4-6"
            ),
            "gemini-2.5-flash": ModelSpec(id="gemini-2.5-flash", provider="gemini", wire_model="gemini-2.5-flash"),
            "ag-m": ModelSpec(id="ag-m", provider="antigravity", wire_model="gemini-3.5-pro"),
            "oc-m": ModelSpec(id="oc-m", provider="opencode", wire_model="gpt-5-nano"),
            "ol-m": ModelSpec(id="ol-m", provider="ollama", wire_model="qwen2.5:7b"),
            "disabled-m": ModelSpec(id="disabled-m", provider="openai", wire_model="x", status="deprecated"),
        },
    )
    models_yaml = tmp_path / "models.yaml"
    import yaml

    models_yaml.write_text(
        yaml.safe_dump(doc.model_dump(mode="json", exclude_none=True), sort_keys=False), encoding="utf-8"
    )
    store = ModelCatalogStore.get_instance()
    store.configure_paths(models_path=models_yaml)
    try:
        # runner direct dispatch checks
        assert (
            await run_provider_discovery(
                ProviderSpec(id="n", display_name="N", discovery=DiscoveryConfigSpec(enabled=False))
            )
        ).status == "skipped"
        assert (await run_provider_discovery(gem_prov, fetcher=_gem_fetcher)).status == "ok"
        assert (await run_provider_discovery(ant_prov, fetcher=_ant_fetcher)).status == "ok"
        assert (await run_provider_discovery(ol_prov, fetcher=_ol_fetcher)).status == "ok"
        assert (await run_provider_discovery(oc_prov, fetcher=_oc_http, include_cli=False)).status == "ok"
        assert (await run_provider_discovery(ag_bare, fetcher=_ag_live)).status == "ok"
        assert (await run_provider_discovery(nr_prov, fetcher=_nr_list_fetcher)).status == "ok"

        async def _smoke_ok(
            _m: str, _u: str, _h: dict[str, str], _b: Optional[dict[str, object]], _l: bool, _t: float
        ) -> ProbeHttpResponse:
            return ProbeHttpResponse(status=200, payload={"ok": True})

        async def _smoke_http_err(
            _m: str, _u: str, _h: dict[str, str], _b: Optional[dict[str, object]], _l: bool, _t: float
        ) -> ProbeHttpResponse:
            return ProbeHttpResponse(status=500, payload={})

        snap = store.get_snapshot()
        for mid in (
            "gemini-2.5-flash",
            "claude-sonnet-4-6",
            "ag-m",
            "oc-m",
            "google/gemini-4-flash",
            "gemini-embed",
            "ol-m",
        ):
            r = resolve_route(mid, snap)
            res = await smoke_probe_model(r, requester=_smoke_ok)
            assert res.ok is True, f"Failed smoke route {mid}: {res}"

        # Chat completions & trailing /models branch on gemini & disabled & missing key & HTTP 500
        r_chat = ResolvedModelRoute(
            canonical_model_id="gpt-x",
            provider_id="openai",
            base_provider_id="openai",
            antigravity_profile_id=None,
            wire_model="gpt-x",
            protocol="openai_chat",
            base_url="https://api.openai.com/v1",
            api_key_env="OPENAI_API_KEY",
            fallback_api_key_envs=(),
            extra_headers={},
            extra_body={},
            enabled=True,
            provider_enabled=True,
            model_enabled=True,
            model_spec=None,
            provider_spec=doc.providers["openai"],
        )
        assert (await smoke_probe_model(r_chat, requester=_smoke_ok)).ok is True
        err_500 = await smoke_probe_model(r_chat, requester=_smoke_http_err)
        assert err_500.ok is False and err_500.error == "HTTP 500"
        r_gem_models = ResolvedModelRoute(
            canonical_model_id="g",
            provider_id="gemini",
            base_provider_id="gemini",
            antigravity_profile_id=None,
            wire_model="gemini-2.5-flash",
            protocol="google_gemini",
            base_url="https://generativelanguage.googleapis.com/v1beta/models",
            api_key_env="GEMINI_API_KEY",
            fallback_api_key_envs=(),
            extra_headers={},
            extra_body={},
            enabled=True,
            provider_enabled=True,
            model_enabled=True,
            model_spec=None,
            provider_spec=doc.providers["gemini"],
        )
        assert (await smoke_probe_model(r_gem_models, requester=_smoke_ok)).ok is True
        assert (await smoke_probe_model(resolve_route("disabled-m", snap), requester=_smoke_ok)).ok is False
        monkeypatch.delenv("OPENAI_API_KEY", raising=False)
        assert "missing_api_key" in ((await smoke_probe_model(r_chat, requester=_smoke_ok)).error or "")

        # Verify _build_smoke_request header branches with empty tokens cleanly
        from monika.infrastructure.discovery.runner import _build_smoke_request

        assert "x-goog-api-key" not in _build_smoke_request(r_gem_models, None)[2]
        r_ant = resolve_route("claude-sonnet-4-6", snap)
        assert "x-api-key" not in _build_smoke_request(r_ant, None)[2]
        monkeypatch.setattr("monika.infrastructure.auth.antigravity_bridge.get_antigravity_bridge_token", lambda: None)
        assert "Authorization" not in _build_smoke_request(resolve_route("ag-m", snap), None)[2]

        adapter = InfrastructureModelDiscoveryAdapter(fetcher=_or_fetcher, requester=_smoke_ok, acp_lister=_oc_acp)
        assert isinstance(adapter, ModelDiscoveryPort)
        assert (await adapter.discover_provider("unknown_prov")).status == "error"
        assert (await adapter.discover_provider("openrouter", allow_local=False)).status == "ok"
        all_res = await adapter.discover_all(provider_ids=("openrouter", ""))
        assert "openrouter" in all_res
        all_enabled = await adapter.discover_all()
        assert "none_prov" not in all_enabled
        assert (await adapter.probe_model("gemini-2.5-flash")).ok is True
    finally:
        store.clear_path_overrides()
