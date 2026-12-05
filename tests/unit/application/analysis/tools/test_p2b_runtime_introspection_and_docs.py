from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
import time
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from monika.application.agent.chat._interactive_prompt_blocks import (
    MONIKA_SELF_HELP_GUIDANCE,
    build_concise_runtime_snapshot,
)
from monika.application.analysis.tools.definitions.groups import OPERATOR_INTERACTIVE_TOOLS
from monika.application.analysis.tools.domain import doc_index_tool, file_tools
from monika.application.analysis.tools.handlers import runtime_introspection_tools as rit_mod
from monika.core.security.tool_classification import CORE_META_TOOLS
from monika.core.telemetry.tracing.exporters import TraceRecord, global_trace_store
from monika.domain.ports.runtime_introspection_port import RuntimeIntrospectionPort
from monika.infrastructure.adapters.runtime_introspection_adapter import InfrastructureRuntimeIntrospectionAdapter
from monika.infrastructure.llm.rate_limiting.gemini_rate_limiter import GeminiRateLimiter
from monika.infrastructure.providers.circuit_breaker import ProviderCircuitBreaker


def test_runtime_introspection_adapter_cooldowns_and_quotas() -> None:
    adapter = InfrastructureRuntimeIntrospectionAdapter()
    assert isinstance(adapter, RuntimeIntrospectionPort)

    with ProviderCircuitBreaker._lock:
        old_states = dict(ProviderCircuitBreaker._states)
        old_fails = dict(ProviderCircuitBreaker._consecutive_failures)
        old_until = dict(ProviderCircuitBreaker._open_until)
        old_bl = dict(ProviderCircuitBreaker._blacklisted_models)
        old_blr = dict(ProviderCircuitBreaker._blacklist_reasons)
    with GeminiRateLimiter._STATE_LOCK:
        old_cd = dict(GeminiRateLimiter._cooldowns_mono)
        old_cdr = dict(GeminiRateLimiter._cooldown_reasons)
        old_dc = dict(GeminiRateLimiter._daily_counts)

    try:
        with ProviderCircuitBreaker._lock:
            ProviderCircuitBreaker._states["openai"] = "OPEN"
            ProviderCircuitBreaker._consecutive_failures["openai"] = 3
            ProviderCircuitBreaker._open_until["openai"] = time.time() + 45.0
            ProviderCircuitBreaker._states["anthropic"] = "CLOSED"
            ProviderCircuitBreaker._consecutive_failures["anthropic"] = 0
            ProviderCircuitBreaker._blacklisted_models[("groq", "bad-model")] = time.time() + 120.0
            ProviderCircuitBreaker._blacklisted_models[("groq", "expired-model")] = time.time() - 10.0
            ProviderCircuitBreaker._blacklist_reasons[("groq", "bad-model")] = "sk-1234567890abcdefghijklmnopqr"

        with GeminiRateLimiter._STATE_LOCK:
            GeminiRateLimiter._cooldowns_mono[("gemini-4-hydrogen", "k1")] = time.monotonic() + 30.0
            GeminiRateLimiter._cooldowns_mono[("gemini-old", "k2")] = time.monotonic() - 10.0
            GeminiRateLimiter._cooldown_reasons[("gemini-4-hydrogen", "k1")] = "429 quota"
            daily_map: dict[object, object] = GeminiRateLimiter._daily_counts
            daily_map["bad-entry"] = "skip"
            GeminiRateLimiter._daily_counts[("gemini-4-hydrogen", "k1")] = {"date": "2026-12-05", "count": 7}

        snap = adapter.get_provider_cooldowns_and_quotas()
        assert len(snap["provider_circuits"]) >= 1
        assert snap["blacklisted_models"][0]["model"] == "bad-model"
        assert "[REDACTED" in snap["blacklisted_models"][0]["reason"]
        assert snap["gemini_cooldowns"][0]["key"] == "gemini-4-hydrogen"
        assert snap["gemini_daily_counts"]["gemini-4-hydrogen"]["requests"] == 7
    finally:
        with ProviderCircuitBreaker._lock:
            ProviderCircuitBreaker._states.clear()
            ProviderCircuitBreaker._states.update(old_states)
            ProviderCircuitBreaker._consecutive_failures.clear()
            ProviderCircuitBreaker._consecutive_failures.update(old_fails)
            ProviderCircuitBreaker._open_until.clear()
            ProviderCircuitBreaker._open_until.update(old_until)
            ProviderCircuitBreaker._blacklisted_models.clear()
            ProviderCircuitBreaker._blacklisted_models.update(old_bl)
            ProviderCircuitBreaker._blacklist_reasons.clear()
            ProviderCircuitBreaker._blacklist_reasons.update(old_blr)
        with GeminiRateLimiter._STATE_LOCK:
            GeminiRateLimiter._cooldowns_mono.clear()
            GeminiRateLimiter._cooldowns_mono.update(old_cd)
            GeminiRateLimiter._cooldown_reasons.clear()
            GeminiRateLimiter._cooldown_reasons.update(old_cdr)
            GeminiRateLimiter._daily_counts.clear()
            GeminiRateLimiter._daily_counts.update(old_dc)


@pytest.mark.asyncio
async def test_inspect_monika_runtime_all_sections_and_redaction(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    exec_settings = {
        "paper_trading": {"enabled": True},
        "trading": {"risk": {"risk_percent_per_trade": 1.0}},
        "telegram": {"bot_token": "123456789:ABCDEFGHIJKLMNOPQRSTUVWXYZ123456789"},
        "llm": {
            "providers": {"gemini": {"api_key": "AIzaSyD-secret-key-value-1234567890123456"}},
            "model_catalog": {
                "bad-cat": "skip",
                "gemini-4-hydrogen": {"provider": "gemini", "supports_tool_calling": True, "supports_vision": True},
            },
            "task_roles": {
                "bad-role": "skip",
                "chat_fast": {"primary": "gemini-4-hydrogen", "provider": "gemini", "thinking": "none"},
                "chat_medium": {"primary": "gemini-4-hydrogen", "provider": "gemini", "thinking": "medium"},
                "chat_deep": {"primary": "gemini-4-hydrogen", "provider": "gemini", "thinking": "high"},
            },
        },
        "secret_notes": ["sk-ant-secretvalue1234567890abcdef"],
    }
    exec_obj = SimpleNamespace(settings=exec_settings)

    # Rejection cases
    assert (await rit_mod.handle_inspect_monika_runtime({"section": "unknown_x"}, executor=exec_obj))[
        "status"
    ] == "REJECTED"
    assert (await rit_mod.handle_inspect_monika_runtime({"section": "summary", "query": 123}, executor=exec_obj))[
        "status"
    ] == "REJECTED"

    # Config section redaction + query + bounds
    cfg_res = await rit_mod.handle_inspect_monika_runtime({"section": "config", "query": "trading"}, executor=exec_obj)
    assert cfg_res["status"] == "SUCCESS"
    assert "trading" in cfg_res["config"]
    assert "risk_percent_per_trade" in cfg_res["schema_bounds"]["trading.risk"]
    cfg_full = await rit_mod.handle_inspect_monika_runtime({"section": "config"}, executor=exec_obj)
    assert cfg_full["config"]["telegram"]["bot_token"] == "[REDACTED]"

    # Traces section with error & slow span
    global_trace_store.record_span(
        TraceRecord(
            trace_id="t1",
            span_id="s_err",
            parent_span_id=None,
            name="tool.fail_test",
            kind="tool",
            start_time="2026-12-05T00:00:00+00:00",
            end_time="2026-12-05T00:00:01.5+00:00",
            duration_ms=1500.0,
            status="ERROR",
            attributes={"token": "secret123"},
        )
    )
    try:
        tr_res = await rit_mod.handle_inspect_monika_runtime({"section": "traces", "query": "fail_test"})
        assert tr_res["error_count"] >= 1
        assert tr_res["slow_count_ge_1000ms"] >= 1
        assert len(tr_res["recent_spans"]) >= 1
    finally:
        if global_trace_store._spans and global_trace_store._spans[-1].span_id == "s_err":
            global_trace_store._spans.pop()

    # Plugins (none loaded -> fake engine)
    with patch("monika.application.plugins.engine.engine.get_plugin_engine", return_value=None):
        assert (await rit_mod.handle_inspect_monika_runtime({"section": "plugins"}))["loaded"] is False
    fake_engine = SimpleNamespace(
        plugins={"alpha_plugin": SimpleNamespace(description="Alpha plugin desc", enabled=True)}
    )
    with patch("monika.application.plugins.engine.engine.get_plugin_engine", return_value=fake_engine):
        pl_res = await rit_mod.handle_inspect_monika_runtime({"section": "plugins", "query": "alpha"})
        assert pl_res["count"] == 1
        assert (await rit_mod.handle_inspect_monika_runtime({"section": "plugins", "query": "nomatch"}))["count"] == 0

    # Skills
    fake_hub = SimpleNamespace(
        list_skills=lambda: [
            "skip-non-dict",
            {"name": "monika-platform-guide", "category": "general", "description": "Guide skill"},
        ]
    )
    with patch("monika.application.skills.skills_hub.get_skills_hub", return_value=fake_hub):
        sk_res = await rit_mod.handle_inspect_monika_runtime({"section": "skills", "query": "guide"})
        assert sk_res["count"] == 1
        assert (await rit_mod.handle_inspect_monika_runtime({"section": "skills", "query": "zzz"}))["count"] == 0

    # Surfaces
    surf_res = await rit_mod.handle_inspect_monika_runtime({"section": "surfaces"})
    assert surf_res["dashboard_panels_count"] >= 1
    assert surf_res["interactive_tools_count"] == len(OPERATOR_INTERACTIVE_TOOLS)

    # Health, Models, MCP, Missions, Summary (mocking DB/async boundaries cleanly)
    fake_mission = SimpleNamespace(
        mission_id="m1", archetype="research", status="RUNNING", current_wave=2, goal="Test goal"
    )
    with (
        patch(
            "monika.application.services.dashboard_query_service.DashboardQueryService.get_health",
            new_callable=AsyncMock,
            return_value={"status": "ok"},
        ),
        patch(
            "monika.application.services.dashboard_query_service.DashboardQueryService.get_llm_quota_summary",
            new_callable=AsyncMock,
            return_value={"slots": {}},
        ),
        patch(
            "monika.application.services.settings_vault_service.SettingsVaultService.list_mcp_clients",
            new_callable=AsyncMock,
            return_value={"status": "success", "count": 0, "servers": []},
        ),
        patch.object(
            rit_mod,
            "resolve_port",
            side_effect=[
                InfrastructureRuntimeIntrospectionAdapter(),
                SimpleNamespace(get_mcp_clients_status=lambda **kw: {}),
                SimpleNamespace(list_missions=AsyncMock(return_value=[fake_mission])),
                SimpleNamespace(list_missions=AsyncMock(return_value=[fake_mission])),
            ],
        ),
    ):
        assert (await rit_mod.handle_inspect_monika_runtime({"section": "health"}))["health"]["status"] == "ok"
        assert (
            await rit_mod.handle_inspect_monika_runtime(
                {"section": "models", "query": "gemini-4-hydrogen"}, executor=exec_obj
            )
        )["catalog_count"] == 1
        assert (await rit_mod.handle_inspect_monika_runtime({"section": "mcp"}, executor=exec_obj))[
            "mcp_status"
        ] == "success"
        ms_ok = await rit_mod.handle_inspect_monika_runtime({"section": "missions", "query": "Test"})
        assert ms_ok["count"] == 1
        assert (await rit_mod.handle_inspect_monika_runtime({"section": "missions", "query": "nomatch"}))["count"] == 0

    # Extra filter/branch coverage for models, surfaces, and offline failures
    with (
        patch(
            "monika.application.services.dashboard_query_service.DashboardQueryService.get_health",
            new_callable=AsyncMock,
            side_effect=RuntimeError("db down"),
        ),
        patch(
            "monika.application.services.dashboard_query_service.DashboardQueryService.get_llm_quota_summary",
            new_callable=AsyncMock,
            side_effect=RuntimeError("quota fail"),
        ),
        patch(
            "monika.application.services.settings_vault_service.SettingsVaultService.list_mcp_clients",
            new_callable=AsyncMock,
            side_effect=RuntimeError("mcp fail"),
        ),
        patch.object(rit_mod, "resolve_port", side_effect=RuntimeError("no port")),
    ):
        assert (await rit_mod.handle_inspect_monika_runtime({"section": "health"}))["status"] == "SUCCESS"
        mcp_deg = await rit_mod.handle_inspect_monika_runtime({"section": "mcp"}, executor=exec_obj)
        assert mcp_deg["status"] == "SUCCESS" and mcp_deg["mcp_status"] == "degraded"
        assert (await rit_mod.handle_inspect_monika_runtime({"section": "missions"}))["available"] is False
        models_nomatch = await rit_mod.handle_inspect_monika_runtime(
            {"section": "models", "query": "nonexistent-model"}, executor=exec_obj
        )
        assert models_nomatch["catalog_count"] == 0 and models_nomatch["task_roles_count"] == 0
        sum_res = await rit_mod.RuntimeIntrospectionHandler().execute(
            {"section": "summary"}, session=None, executor=exec_obj
        )
        assert sum_res["mode"] == "PAPER"

    empty_panels = tmp_path / "no_fe"
    empty_panels.mkdir()
    monkeypatch.setattr(rit_mod, "get_repo_root", lambda: empty_panels)
    assert rit_mod._collect_surfaces_section()["dashboard_panels_count"] == 0

    # Settings fallback when executor has no settings
    cfg_dir = tmp_path / "cfg"
    cfg_dir.mkdir()
    monkeypatch.setattr(rit_mod, "get_config_dir", lambda: cfg_dir)
    assert rit_mod._load_effective_settings(None) == {}
    (cfg_dir / "settings.yaml").write_text("paper_trading:\n  enabled: true\n", encoding="utf-8")
    assert rit_mod._load_effective_settings(None)["paper_trading"]["enabled"] is True


@pytest.mark.asyncio
async def test_search_system_docs_max_chars_and_prompt_header(tmp_path: Path) -> None:
    # Doc search on isolated synthetic repo tree + live repo smoke
    (tmp_path / "PRD.md").write_text(
        "# Architecture\n## RiskGate Limits\nRiskGate enforces drawdown caps.\n" + "x" * 1000, encoding="utf-8"
    )
    designs_dir = tmp_path / "docs" / "designs"
    designs_dir.mkdir(parents=True)
    (designs_dir / "SITEMAP.md").write_text("# Design Sitemap\nRiskGate design spec\n", encoding="utf-8")
    (tmp_path / "STRUCTURE.md").write_text("src/monika/domain/risk/risk_gate.py\n", encoding="utf-8")
    (tmp_path / "INDEX.md").write_text("class RiskGate\n", encoding="utf-8")
    types_dir = tmp_path / "frontend" / "src" / "types"
    types_dir.mkdir(parents=True)
    (types_dir / "openapi.json").write_text(
        json.dumps(
            {
                "paths": {
                    "/api/v1/risk/state": {
                        "get": {"summary": "RiskGate telemetry", "operationId": "getRisk", "tags": ["Risk"]},
                        "bad": "skip",
                    },
                    "skip-non-dict": "x",
                }
            }
        ),
        encoding="utf-8",
    )
    panels_dir = tmp_path / "frontend" / "src" / "components" / "panels"
    panels_dir.mkdir(parents=True)
    (panels_dir / "RiskPanel.tsx").write_text(
        "export function RiskPanel() { return <div>RiskGate</div>; }\n", encoding="utf-8"
    )
    (panels_dir / "Other.md").write_text("ignored non tsx\n", encoding="utf-8")

    # Diverse round-robin results + Indonesian/English stopword stripping + duplicate term dedup
    (tmp_path / "PRD.md").write_text(
        "\n\n# Architecture\n## RiskGate Limits\nRiskGate enforces drawdown caps.\n" + "x" * 1000, encoding="utf-8"
    )
    diversified = doc_index_tool.search_system_docs_impl(
        query="apa bagaimana cara RiskGate riskgate bekerja?",
        doc="all",
        max_sections=6,
        repo_root=tmp_path,
    )
    assert diversified["status"] == "SUCCESS"
    assert diversified["terms"] == ["riskgate", "bekerja"]
    sources = {r["source"] for r in diversified["results"]}
    assert "PRD.md" in sources and "frontend/src/types/openapi.json" in sources

    # Single-doc scopes + openapi tag/body score + missing repo files branch
    assert doc_index_tool.search_system_docs_impl(query="sitemap", doc="designs", repo_root=tmp_path)["count"] == 1
    assert doc_index_tool.search_system_docs_impl(query="risk_gate", doc="structure", repo_root=tmp_path)["count"] == 1
    assert doc_index_tool.search_system_docs_impl(query="RiskGate", doc="index", repo_root=tmp_path)["count"] == 1
    assert doc_index_tool.search_system_docs_impl(query="state", doc="openapi", repo_root=tmp_path)["count"] == 1
    assert doc_index_tool.search_system_docs_impl(query="get", doc="openapi", repo_root=tmp_path)["count"] == 1
    assert doc_index_tool.search_system_docs_impl(query="Risk", doc="openapi", repo_root=tmp_path)["count"] == 1
    assert doc_index_tool.search_system_docs_impl(query="zzznomatch", doc="openapi", repo_root=tmp_path)["count"] == 0
    assert (
        doc_index_tool.search_system_docs_impl(query="riskpanel nomatch", doc="frontend", repo_root=tmp_path)["count"]
        == 1
    )
    assert doc_index_tool.search_system_docs_impl(query="nomatchxyz", doc="frontend", repo_root=tmp_path)["count"] == 0
    empty_repo = tmp_path / "empty_repo"
    empty_repo.mkdir()
    assert doc_index_tool.search_system_docs_impl(query="RiskGate", doc="all", repo_root=empty_repo)["count"] == 0

    assert doc_index_tool.search_system_docs_impl(query="   ", repo_root=tmp_path)["status"] == "ERROR"
    assert doc_index_tool._score_openapi("bad.json", "{bad json", ["risk"]) == []
    assert doc_index_tool._score_openapi("empty.json", '{"paths": "bad"}', ["risk"]) == []

    # Real repo doc search handler invocation
    raw_json_res = await doc_index_tool.handle_search_system_docs(
        doc_index_tool.SearchSystemDocsInput(query="RiskGate config", doc="prd", max_sections=3)
    )
    parsed_res = json.loads(raw_json_res)
    assert parsed_res["status"] == "SUCCESS"
    assert parsed_res["count"] >= 1

    # read_file max_chars pagination guard
    big_file = tmp_path / "big_doc.txt"
    big_file.write_text("\n".join(f"line {i} " + "A" * 40 for i in range(60)), encoding="utf-8")
    truncated_res = await file_tools.handle_read_file(
        file_tools.ReadFileInput(path=str(big_file), offset=1, limit=200, max_chars=500)
    )
    assert "[TRUNCATED at 500 chars" in truncated_res

    # Registration & Prompt verification
    assert {"inspect_monika_runtime", "search_system_docs"}.issubset(CORE_META_TOOLS)
    assert "inspect_monika_runtime" in MONIKA_SELF_HELP_GUIDANCE
    assert "search_system_docs" in MONIKA_SELF_HELP_GUIDANCE
    snap = build_concise_runtime_snapshot(
        paper_enabled=True,
        active_chat_models={
            "llm": {"task_roles": {"chat_fast": {"primary": "gemini-4-hydrogen"}}},
            "trading": {"risk": {"risk_percent_per_trade": 1.0}},
        },
    )
    assert "Chat Models: fast=gemini-4-hydrogen" in snap
    assert len(snap) < 900
