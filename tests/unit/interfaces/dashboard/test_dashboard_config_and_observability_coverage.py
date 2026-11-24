from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import BaseModel

from monika.core.telemetry.tracing.exporters import global_trace_store
from monika.interfaces.dashboard import api as api_mod
from monika.interfaces.dashboard.routes import common as common_mod
from monika.interfaces.dashboard.routes import config as config_mod
from monika.interfaces.dashboard.routes import config_profiles as profiles_mod
from monika.interfaces.dashboard.routes import config_redaction as redact_mod
from monika.interfaces.dashboard.routes import observability_graph as graph_mod


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    for var in ("DASHBOARD_API_KEY", "DASHBOARD_API_KEYS", "SETTINGS_PATH"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("SETTINGS_PATH", str(tmp_path / "settings.yaml"))
    common_mod._dependencies.clear()
    yield
    common_mod._dependencies.clear()


# ---------------------------------------------------------------------------
# config.py, config_profiles.py, config_redaction.py
# ---------------------------------------------------------------------------


async def test_config_routes_and_reload_helpers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("DASHBOARD_API_KEYS", "admin:adm_k")
    cfg_file = tmp_path / "settings.yaml"
    cfg_file.write_text("paper_trading:\n  enabled: true\n", encoding="utf-8")

    # _resolve_settings_path fallback when api._get_settings_path raises or api missing
    with monkeypatch.context() as mp:
        mp.setattr(api_mod, "_get_settings_path", lambda: (_ for _ in ()).throw(RuntimeError("boom")))
        assert config_mod._resolve_settings_path()
    saved_api = sys.modules.pop("monika.interfaces.dashboard.api", None)
    try:
        assert config_mod._resolve_settings_path()
    finally:
        if saved_api is not None:
            sys.modules["monika.interfaces.dashboard.api"] = saved_api

    # reload_runtime_components: both success and error paths
    bad_reloader = MagicMock()
    bad_reloader.check_and_reload.side_effect = RuntimeError("reload err")
    bad_gate = MagicMock()
    bad_gate.update_parameters.side_effect = RuntimeError("gate err")
    runtime_settings: dict = {"old": 1}
    common_mod.set_dashboard_dependencies(
        risk_parameter_reloader=bad_reloader,
        risk_gate=bad_gate,
        settings=runtime_settings,
    )
    with (
        patch("monika.core.config.config_manager.ConfigManager.get_instance", side_effect=RuntimeError("cm")),
        patch(
            "monika.application.analysis.strategies.registry.StrategyRegistry.invalidate_tier_cache",
            side_effect=RuntimeError("reg"),
        ),
    ):
        assert config_mod.reload_runtime_components({"new": 2}) is True
        assert runtime_settings == {"new": 2}

    good_reloader = MagicMock()
    good_reloader.check_and_reload.return_value = True
    good_gate = MagicMock()
    merged_same = {"k": "v"}
    common_mod.set_dashboard_dependencies(
        risk_parameter_reloader=good_reloader,
        risk_gate=good_gate,
        settings=merged_same,
    )
    with (
        patch("monika.core.config.config_manager.ConfigManager.get_instance") as mock_cm,
        patch("monika.application.analysis.strategies.registry.StrategyRegistry.invalidate_tier_cache"),
    ):
        assert config_mod.reload_runtime_components(merged_same) is True
        mock_cm.return_value.check_for_updates.assert_called_once()

    common_mod._dependencies.clear()
    with (
        patch("monika.core.config.config_manager.ConfigManager.get_instance", side_effect=RuntimeError("cm")),
        patch("monika.application.analysis.strategies.registry.StrategyRegistry.invalidate_tier_cache"),
    ):
        assert config_mod.reload_runtime_components({"x": 1}) is False

    # HTTP routes
    transport = ASGITransport(app=api_mod.app, client=("127.0.0.1", 50000))
    async with AsyncClient(transport=transport, base_url="http://test", headers={"X-API-Key": "adm_k"}) as client:
        # get_config_settings when file missing vs read failure
        missing_cfg = tmp_path / "absent.yaml"
        dir_cfg = tmp_path / "dir_cfg"
        dir_cfg.mkdir()
        with (
            monkeypatch.context() as mp,
            patch("monika.core.config.settings.load_settings", return_value={"paper_trading": {"enabled": True}}),
        ):
            mp.chdir(tmp_path)
            mp.setenv("SETTINGS_PATH", str(missing_cfg))
            r_absent = await client.get("/api/v1/config/settings")
            assert r_absent.status_code == 200 and r_absent.json()["raw_yaml"] == ""

            mp.setenv("SETTINGS_PATH", str(dir_cfg))
            r_read_err = await client.get("/api/v1/config/settings")
            assert r_read_err.status_code == 200 and r_read_err.json()["raw_yaml"] == ""

        # get_config_schema error branch
        with patch(
            "monika.core.config.schemas.TradingAgentConfig.model_json_schema", side_effect=RuntimeError("schema")
        ):
            assert (await client.get("/api/v1/config/schema")).status_code == 500

        # plugin schemas (no engine, plugin with model, broken model, no model)
        class _GoodCfg(BaseModel):
            enabled: bool = True

        class _BrokenCfg:
            @staticmethod
            def model_json_schema():
                raise RuntimeError("broken")

        fake_engine = SimpleNamespace(
            plugins={
                "p_good": SimpleNamespace(config_model=_GoodCfg),
                "p_bad": SimpleNamespace(config_model=_BrokenCfg),
                "p_none": SimpleNamespace(config_model=None),
            }
        )
        with patch("monika.application.plugins.engine.engine.get_plugin_engine", return_value=None):
            assert (await client.get("/api/v1/config/plugins/schemas")).json() == {}
            assert (await client.get("/api/v1/config/plugins/p_x/schema")).json()["title"] == "P_xConfig"

        with patch("monika.application.plugins.engine.engine.get_plugin_engine", return_value=fake_engine):
            all_s = (await client.get("/api/v1/config/plugins/schemas")).json()
            assert set(all_s.keys()) == {"p_good", "p_bad", "p_none"}
            assert (await client.get("/api/v1/config/plugins/p_good/schema")).json()["title"] == "_GoodCfg"
            assert (await client.get("/api/v1/config/plugins/p_bad/schema")).json()["title"] == "P_badConfig"
            assert (await client.get("/api/v1/config/plugins/p_none/schema")).json()["title"] == "P_noneConfig"

        # update_config_settings PaperGraduationGateError, generic validation error, and success
        from monika.application.services.config_management_service import PaperGraduationGateError

        with patch(
            "monika.application.services.config_management_service.ConfigManagementService.update_settings",
            new_callable=AsyncMock,
            side_effect=PaperGraduationGateError("blocked", closed_trades=2, win_rate_pct=25.0),
        ):
            r_gate = await client.put(
                "/api/v1/config/settings", json={"settings": {"paper_trading": {"enabled": False}}}
            )
            assert r_gate.status_code == 403
            assert r_gate.json()["status"] == "graduation_blocked"

        with patch(
            "monika.application.services.config_management_service.ConfigManagementService.update_settings",
            new_callable=AsyncMock,
            side_effect=ValueError("bad cfg"),
        ):
            assert (await client.put("/api/v1/config/settings", json={"settings": {}})).status_code == 422

        with patch(
            "monika.application.services.config_management_service.ConfigManagementService.update_settings",
            new_callable=AsyncMock,
            return_value={
                "message": "ok",
                "backup_path": "a.bak",
                "timestamped_backup": "b.bak",
                "reloaded": True,
                "paper_trading_enabled": True,
            },
        ):
            assert (await client.put("/api/v1/config/settings", json={"settings": {}})).status_code == 200

        # strategy-profiles, strategy-profile, strategy-toggle endpoints
        with (
            monkeypatch.context() as mp,
            patch(
                "monika.application.services.dashboard_query_service.DashboardQueryService.record_activity",
                new_callable=AsyncMock,
            ),
        ):
            mp.setenv("SETTINGS_PATH", str(cfg_file))
            r_list = await client.get("/api/v1/config/strategy-profiles")
            assert r_list.status_code == 200
            r_prof = await client.post(
                "/api/v1/config/strategy-profile",
                json={"profile_id": "profile_a_conservative", "decision_mode": "hybrid", "max_risk_amount_usd": 100.0},
            )
            assert r_prof.status_code == 200
            r_tog = await client.post(
                "/api/v1/config/strategy-toggle",
                json={"strategy_id": "connors_rsi2_equity", "enabled": True},
            )
            assert r_tog.status_code == 200


async def test_config_profiles_edge_cases(tmp_path: Path):
    cfg_file = tmp_path / "settings.yaml"
    cfg_file.write_text("paper_trading:\n  enabled: true\n", encoding="utf-8")
    assert "paper_trading" in profiles_mod._read_text_sync(str(cfg_file))

    # _toggle_strategy_write_sync on missing file & empty yaml
    missing_p = tmp_path / "new_settings.yaml"
    res_new = profiles_mod._toggle_strategy_write_sync(missing_p, "connors_rsi2_equity", False)
    assert isinstance(res_new, dict)

    non_dict = tmp_path / "empty_settings.yaml"
    non_dict.write_text("# empty\n", encoding="utf-8")
    res_nd = profiles_mod._toggle_strategy_write_sync(non_dict, "connors_rsi2_equity", True)
    assert isinstance(res_nd, dict)

    # list_strategy_profiles_impl when load_settings raises -> container fallback
    common_mod.set_dashboard_dependencies(settings={"trading": {"strategy_profile": "ai_only"}})
    cfg_file.write_text("bad: [", encoding="utf-8")
    with patch("monika.core.config.settings.load_settings", side_effect=RuntimeError("yaml err")):
        listed = await profiles_mod.list_strategy_profiles_impl(str(cfg_file))
        assert listed["active_profile"] == "ai_only"

    # select_strategy_profile_impl variants
    for dm in ("quant_profile", "hybrid", "ai_only"):
        with patch(
            "monika.application.services.dashboard_query_service.DashboardQueryService.record_activity",
            new_callable=AsyncMock,
        ):
            req = profiles_mod.StrategyProfileSelectRequest(
                profile_id="profile_b_optimal",
                decision_mode=dm,
                clear_max_risk_usd_cap=True,
            )
            out = await profiles_mod.select_strategy_profile_impl(req, str(tmp_path / "p.yaml"), lambda _: True)
            assert out["decision_mode"] == dm

    bad_dm = await profiles_mod.select_strategy_profile_impl(
        profiles_mod.StrategyProfileSelectRequest(profile_id="profile_b_optimal", decision_mode="bogus"),
        str(tmp_path / "p.yaml"),
        lambda _: True,
    )
    assert bad_dm.status_code == 422

    bad_prof = await profiles_mod.select_strategy_profile_impl(
        profiles_mod.StrategyProfileSelectRequest(profile_id="nonexistent_profile"),
        str(tmp_path / "p.yaml"),
        lambda _: True,
    )
    assert bad_prof.status_code == 422

    low_cap = await profiles_mod.select_strategy_profile_impl(
        profiles_mod.StrategyProfileSelectRequest(profile_id="profile_b_optimal", max_risk_amount_usd=5.0),
        str(tmp_path / "p.yaml"),
        lambda _: True,
    )
    assert low_cap.status_code == 422

    with patch(
        "monika.core.config.strategy_profiles.StrategyProfileService.apply_profile", side_effect=RuntimeError("disk")
    ):
        apply_err = await profiles_mod.select_strategy_profile_impl(
            profiles_mod.StrategyProfileSelectRequest(profile_id="profile_b_optimal"),
            str(tmp_path / "p.yaml"),
            lambda _: True,
        )
        assert apply_err.status_code == 422

    # toggle_strategy_state_impl validation & error branches
    empty_sid = await profiles_mod.toggle_strategy_state_impl(
        profiles_mod.StrategyToggleRequest(strategy_id="   ", enabled=True),
        tmp_path / "p.yaml",
        lambda _: True,
    )
    assert empty_sid.status_code == 422

    with patch("monika.core.config.schemas.TradingAgentConfig.model_validate", side_effect=ValueError("invalid")):
        tog_err = await profiles_mod.toggle_strategy_state_impl(
            profiles_mod.StrategyToggleRequest(strategy_id="x", enabled=True),
            tmp_path / "p.yaml",
            lambda _: True,
        )
        assert tog_err.status_code == 422


def test_config_redaction_all_branches(monkeypatch: pytest.MonkeyPatch):
    # redact_string_secrets exception fallbacks
    with monkeypatch.context() as mp:
        mp.setitem(sys.modules, "monika.core.security.log_redactor", None)
        mp.setitem(sys.modules, "monika.core.security.credential_vault", None)
        assert redact_mod.redact_string_secrets("plain text") == "plain text"

    # mask_sensitive_data branches
    payload = {
        "max_tokens": 100,
        "api_key": "",
        "secret_flag": True,
        "password": None,
        "token": "actual_secret",
        123: {"nested_secret": "hide_me"},
        "api_keys": ["", True, {"secret_key": "v"}, "raw_secret"],
        "notes": ["hello", 42],
        "empty_str": "",
    }
    masked = redact_mod.mask_sensitive_data(payload)
    assert masked["max_tokens"] == 100
    assert masked["api_key"] == ""
    assert masked["secret_flag"] is True
    assert masked["password"] is None
    assert masked["token"] == "********"
    assert masked[123]["nested_secret"] == "********"
    assert masked["api_keys"] == ["", True, {"secret_key": "********"}, "********"]
    assert masked["notes"] == ["hello", 42]
    assert redact_mod.mask_sensitive_data("standalone") == "standalone"
    assert redact_mod.mask_sensitive_data("", parent_key="api_key") == ""
    assert redact_mod.mask_sensitive_data("standalone", parent_key="api_key") == "********"
    assert redact_mod.mask_sensitive_data(999) == 999

    # mask_yaml_text branches
    assert redact_mod.mask_yaml_text("") == ""
    yaml_sample = (
        "# comment\n"
        "api_keys: [a, b]\n"
        "secret_token: 'my_secret'\n"
        "bot_tokens:   \n"
        "  - 'tok_1'\n"
        "  - '   '\n"
        "  # nested comment inside sensitive block\n"
        "  non_list: 1\n"
        "trading:\n"
        "  enabled: true\n"
    )
    out = redact_mod.mask_yaml_text(yaml_sample)
    assert "api_keys: [********]" in out
    assert "secret_token: '" in out
    assert "my_secret" not in out
    assert "  - '********'" in out
    assert "tok_1" not in out


# ---------------------------------------------------------------------------
# intelligence, memory, observability, observability_graph, trace_search
# ---------------------------------------------------------------------------


async def test_intelligence_memory_observability_and_trace_search(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("DASHBOARD_API_KEYS", "admin:adm_k")
    transport = ASGITransport(app=api_mod.app, client=("127.0.0.1", 50000))
    async with AsyncClient(transport=transport, base_url="http://test", headers={"X-API-Key": "adm_k"}) as client:
        # intelligence invalid skill names & harness library non-empty
        assert (await client.get("/api/v1/skills/bad!name/stats")).status_code == 400
        assert (await client.post("/api/v1/skills/bad!name/deprecate", json={"reason": "x"})).status_code == 400

        fake_lib = MagicMock()
        fake_lib.list_domains_async = AsyncMock(return_value=["EURUSD_TREND"])
        fake_lib.list_entries_async = AsyncMock(return_value=[{"run": 1}])
        with patch(
            "monika.application.analysis.recursive_harness.service.get_harness_service",
            return_value=SimpleNamespace(library=fake_lib),
        ):
            r_lib = await client.get("/api/v1/harness/library")
            assert r_lib.status_code == 200
            assert r_lib.json()["total_domains"] == 1

        # memory error & rollback paths
        with (
            patch(
                "monika.interfaces.dashboard.routes.memory.MemoryQueryService.get_reflections",
                new_callable=AsyncMock,
                side_effect=RuntimeError("db"),
            ),
            patch(
                "monika.interfaces.dashboard.routes.memory.MemoryQueryService.get_lessons",
                new_callable=AsyncMock,
                side_effect=RuntimeError("db"),
            ),
            patch(
                "monika.interfaces.dashboard.routes.memory.MemoryQueryService.get_playbooks",
                new_callable=AsyncMock,
                side_effect=RuntimeError("db"),
            ),
            patch(
                "monika.interfaces.dashboard.routes.memory.MemoryQueryService.search_memory",
                new_callable=AsyncMock,
                side_effect=RuntimeError("db"),
            ),
            patch("monika.interfaces.dashboard.routes.memory.MemoryQueryService.get_playbook_history", return_value=[]),
        ):
            assert (await client.get("/api/v1/memory/reflections")).status_code == 500
            assert (await client.get("/api/v1/memory/lessons")).status_code == 500
            assert (await client.get("/api/v1/memory/playbooks")).json() == []
            assert (await client.post("/api/v1/memory/search", json={"query": "x"})).status_code == 500
            assert (await client.get("/api/v1/memory/playbooks/pb1/history")).json() == []

        with patch(
            "monika.interfaces.dashboard.routes.memory.MemoryQueryService.rollback_playbook", return_value=False
        ):
            assert (
                await client.post("/api/v1/memory/playbooks/pb1/rollback", json={"target_hash": "h1"})
            ).status_code == 400
        with patch("monika.interfaces.dashboard.routes.memory.MemoryQueryService.rollback_playbook", return_value=True):
            assert (await client.post("/api/v1/memory/playbooks/pb1/rollback")).status_code == 200

        # observability + trace_search
        fake_span_obj = MagicMock()
        fake_span_obj.name = "llm:call"
        fake_span_obj.duration_ms = 20000.0
        fake_span_obj.status = "OK"
        fake_span_obj.error = None
        fake_span_obj.start_time = "2026-01-01T00:00:00Z"
        fake_span_obj.attributes = {
            "llm.provider": "gemini",
            "llm.model": "flash",
            "input_tokens": 10,
            "output_tokens": 5,
            "cost_usd": 0.001,
            "cycle_id": "c1",
        }
        fake_span_obj.to_dict.return_value = {"name": "llm:call", "duration_ms": 20000.0}

        tool_spans = [
            {"name": "t_fast", "duration_ms": 10.0},
            {"name": "t_fast", "duration_ms": 100.0},
            {"name": "t_fast", "duration_ms": 300.0},
            {"name": "t_fast", "duration_ms": 700.0},
            {"name": "t_fast", "duration_ms": 1500.0},
        ]

        with (
            patch(
                "monika.core.telemetry.tracing.exporters.global_trace_store.get_spans",
                side_effect=lambda **kw: tool_spans if kw.get("kind") == "tool" else [],
            ),
            patch(
                "monika.core.telemetry.tracing.exporters.global_trace_store.get_trace_tree",
                side_effect=lambda tid: [] if tid == "missing" else [{"span_id": "1"}],
            ),
            patch(
                "monika.core.telemetry.tracing.exporters.global_trace_store.get_cycle_summary",
                return_value={"total": 0},
            ),
            patch(
                "monika.core.telemetry.tracing.exporters.global_trace_store.search_spans", return_value=[fake_span_obj]
            ),
            patch(
                "monika.application.services.observability_query_service.ObservabilityQueryService.get_playbook_tree",
                new_callable=AsyncMock,
                return_value={"total_rules": 0, "files": [], "rules": []},
            ),
            patch(
                "monika.application.services.observability_query_service.ObservabilityQueryService.get_prompt_cache_metrics",
                new_callable=AsyncMock,
                return_value={"cycles": [], "summary": {}},
            ),
            patch(
                "monika.application.services.observability_query_service.ObservabilityQueryService.get_decision_quality_and_behavioral",
                new_callable=AsyncMock,
                return_value={"status": "ok"},
            ),
        ):
            assert (await client.get("/api/v1/traces")).status_code == 200
            assert (await client.get("/api/v1/traces/missing")).status_code == 404
            assert (await client.get("/api/v1/traces/t1")).status_code == 200
            assert (await client.get("/api/v1/traces/cycle/c1")).status_code == 200
            assert (await client.get("/api/v1/observability/graph-state")).status_code == 200
            assert (await client.get("/api/v1/observability/playbook-tree")).status_code == 200
            assert (await client.get("/api/v1/observability/prompt-cache-metrics")).status_code == 200
            r_tl = await client.get("/api/v1/observability/tool-latencies")
            assert r_tl.status_code == 200 and r_tl.json()["total_tool_calls"] == 5
            assert (await client.get("/api/v1/observability/decision-quality")).status_code == 200
            assert (await client.get("/api/v1/traces/search")).json()["count"] == 1
            assert (await client.get("/api/v1/traces/slow-llm")).json()["count"] == 1

        # trajectories & lineage with and without target_seq
        with patch(
            "monika.application.benchmark.trade_trajectory_logger.TradeTrajectoryLogger.load_recent_trajectories",
            return_value=[{"symbol": "EURUSD"}],
        ):
            assert (await client.get("/api/v1/observability/trajectories")).json()["total"] == 1

        fake_log = MagicMock()
        fake_log.reconstruct_cycle.return_value = {"total_events": 0, "events": []}
        fake_log.verify_cycle_integrity.return_value = (True, None)
        fake_log.trace_decision_lineage.return_value = [MagicMock(to_dict=lambda: {"seq": 1})]
        with patch("monika.core.telemetry.trading_cycle_event_log.get_cycle_event_log", return_value=fake_log):
            r_lin = await client.get("/api/v1/observability/cycles/c1/lineage")
            assert r_lin.status_code == 200 and r_lin.json()["lineage"] == []
            r_lin2 = await client.get("/api/v1/observability/cycles/c1/lineage?target_seq=1")
            assert r_lin2.status_code == 200 and len(r_lin2.json()["lineage"]) == 1

        # operator feedback endpoints
        fake_fb = MagicMock()
        fake_fb.to_dict.return_value = {"rating": 5, "category": "quality"}
        fake_fb_mgr = MagicMock()
        fake_fb_mgr.submit_feedback.return_value = fake_fb
        fake_fb_mgr.get_feedback_for_cycle.return_value = [fake_fb]
        with patch("monika.core.telemetry.operator_feedback.get_operator_feedback_manager", return_value=fake_fb_mgr):
            assert (
                await client.post("/api/v1/observability/cycles/c1/feedback", json={"rating": 5, "category": "quality"})
            ).status_code == 200
            assert (await client.get("/api/v1/observability/cycles/c1/feedback")).json()["total"] == 1

        fake_fb_mgr.submit_feedback.side_effect = ValueError("bad rating")
        with patch("monika.core.telemetry.operator_feedback.get_operator_feedback_manager", return_value=fake_fb_mgr):
            assert (
                await client.post("/api/v1/observability/cycles/c1/feedback", json={"rating": 5, "category": "quality"})
            ).status_code == 422


def _make_span(
    span_id: str,
    name: str,
    kind: str,
    *,
    parent_span_id: str | None = None,
    status: str = "OK",
    error: str | None = None,
    start_time: str = "2026-01-01T00:00:00Z",
    end_time: str | None = "2026-01-01T00:00:01Z",
    duration_ms: float = 120.0,
    attributes: dict | None = None,
):
    return SimpleNamespace(
        span_id=span_id,
        trace_id=attributes.get("cycle_id", "c1") if attributes else "c1",
        parent_span_id=parent_span_id,
        name=name,
        kind=kind,
        status=status,
        error=error,
        start_time=start_time,
        end_time=end_time,
        duration_ms=duration_ms,
        attributes=attributes or {},
    )


def test_observability_graph_all_states(monkeypatch: pytest.MonkeyPatch):
    # 1. Standby when no spans
    monkeypatch.setattr(global_trace_store, "_spans", [])
    stby = graph_mod.build_graph_state_for_cycle()
    assert stby["status"] == "idle"
    assert stby["cycle_id"] == "cycle-standby"

    # 2. Pending cycle (explicit cycle_id with no matching spans)
    monkeypatch.setattr(global_trace_store, "_spans", [])
    pend = graph_mod.build_graph_state_for_cycle(cycle_id="c-missing")
    assert pend["status"] == "pending"

    # 3. Completed cycle with symbol filtering, child LLM spans, skipped & done nodes
    spans_done = [
        _make_span("s0", "cycle:c1", "cycle", attributes={"cycle_id": "c1", "symbols": ["EURUSD", 123]}),
        _make_span("s1", "node:data_gathering", "node", attributes={"cycle_id": "c1", "is_skipped": True}),
        _make_span(
            "s2",
            "node:fundamental_brief",
            "node",
            attributes={"cycle_id": "c1", "input_tokens": 0, "output_tokens": 0},
        ),
        _make_span(
            "s2_llm",
            "llm:macro",
            "llm",
            parent_span_id="s2",
            attributes={"cycle_id": "c1", "input_tokens": 50, "output_tokens": 20, "cost_usd": 0.01},
        ),
        _make_span(
            "s3",
            "node:per_asset_analysis",
            "node",
            attributes={
                "cycle_id": "c1",
                "input_tokens": 100,
                "output_tokens": 40,
                "cost_usd": 0.02,
                "output_payload": {
                    "per_asset": {
                        "EURUSD": {
                            "decision": "buy",
                            "token_usage": {"input_tokens": 10, "output_tokens": 5, "cost_usd": 0.001},
                        }
                    },
                    "symbols": ["EURUSD", "GBPUSD"],
                },
            },
        ),
        _make_span(
            "s3_llm",
            "llm:asset",
            "llm",
            parent_span_id="s3",
            attributes={
                "cycle_id": "c1",
                "symbol": "EURUSD",
                "input_tokens": 15,
                "output_tokens": 8,
                "cost_usd": 0.002,
            },
        ),
        _make_span(
            "s4",
            "node:bull_advocate",
            "node",
            attributes={
                "cycle_id": "c1",
                "output_payload": {"actionable_trades": [{"symbol": "GBPUSD"}], "asset_theses": {}},
            },
        ),
        _make_span(
            "s5",
            "node:debate_judge",
            "node",
            attributes={
                "cycle_id": "c1",
                "output_payload": {"actionable_trades": [["EURUSD", 0.8]], "asset_theses": {}},
            },
        ),
        _make_span(
            "s6",
            "node:risk_gate",
            "node",
            attributes={"cycle_id": "c1", "output_payload": {"evaluated_trades": [{"symbol": "EURUSD"}]}},
        ),
        _make_span(
            "s7",
            "node:execution",
            "node",
            attributes={"cycle_id": "c1", "output_payload": {"executed_orders": [{"symbol": "EURUSD"}]}},
        ),
    ]
    monkeypatch.setattr(global_trace_store, "_spans", spans_done)
    g_eur = graph_mod.build_graph_state_for_cycle(cycle_id="c1", symbol="EURUSD")
    assert g_eur["status"] == "completed"
    node_map = {n["id"]: n for n in g_eur["nodes"]}
    assert node_map["bull_advocate"]["status"] == "skipped"
    assert node_map["bear_dissent"]["status"] == "skipped"
    assert node_map["reflection"]["status"] == "skipped"

    # Filter to GBPUSD so risk_gate and execution become skipped
    g_gbp = graph_mod.build_graph_state_for_cycle(cycle_id="c1", symbol="GBPUSD")
    gbp_map = {n["id"]: n for n in g_gbp["nodes"]}
    assert gbp_map["risk_gate"]["status"] == "skipped"
    assert gbp_map["execution"]["status"] == "skipped"

    # 4. Running node + non-node span fallback + risk_gate empty evaluated_trades + non-dict output_payload
    spans_run = [
        _make_span("r0", "prefetch_data", "custom", end_time=None, attributes={"cycle_id": "c2", "symbol": "XAUUSD"}),
        _make_span(
            "r_asset", "node:per_asset_analysis", "node", attributes={"cycle_id": "c2", "output_payload": "raw_str"}
        ),
        _make_span(
            "r1", "node:risk_gate", "node", attributes={"cycle_id": "c2", "output_payload": {"evaluated_trades": []}}
        ),
    ]
    monkeypatch.setattr(global_trace_store, "_spans", spans_run)
    g_run = graph_mod.build_graph_state_for_cycle(symbol="XAUUSD")
    assert g_run["status"] == "running"

    # 4b. Dict output_payload without per_asset/symbols + non-dict token_usage
    spans_dict = [
        _make_span(
            "d1",
            "node:per_asset_analysis",
            "node",
            attributes={"cycle_id": "c2b", "output_payload": {"per_asset": {"XAUUSD": {"token_usage": "bad"}}}},
        ),
        _make_span("d2", "node:fundamental_brief", "node", attributes={"cycle_id": "c2b", "output_payload": {}}),
        _make_span("d3", "node:per_asset_analysis", "node", attributes={"cycle_id": "c2c", "output_payload": {}}),
        _make_span(
            "d4",
            "node:per_asset_analysis",
            "node",
            attributes={"cycle_id": "c2d", "output_payload": {"symbols": ["EURUSD"]}},
        ),
    ]
    monkeypatch.setattr(global_trace_store, "_spans", spans_dict)
    assert graph_mod.build_graph_state_for_cycle(cycle_id="c2b", symbol="XAUUSD")["cycle_id"] == "c2b"
    assert graph_mod.build_graph_state_for_cycle(cycle_id="c2c")["cycle_id"] == "c2c"
    assert "EURUSD" in graph_mod.build_graph_state_for_cycle(cycle_id="c2d")["available_symbols"]

    # 5. Failed node + cycle_finished via error risk_gate
    spans_fail = [
        _make_span("f1", "node:risk_gate", "node", status="ERROR", error="gate fail", attributes={"cycle_id": "c3"}),
    ]
    monkeypatch.setattr(global_trace_store, "_spans", spans_fail)
    g_fail = graph_mod.build_graph_state_for_cycle(cycle_id="c3")
    assert g_fail["status"] == "failed"

    # 6. Running & completed via cycle_finished else branch (line 308)
    spans_partial = [
        _make_span("p1", "node:fundamental_brief", "node", attributes={"cycle_id": "c4"}),
    ]
    monkeypatch.setattr(global_trace_store, "_spans", spans_partial)
    g_part = graph_mod.build_graph_state_for_cycle(cycle_id="c4")
    assert g_part["status"] == "running"

    spans_fin_pend = [
        _make_span("c5_root", "cycle:c5", "cycle", attributes={"cycle_id": "c5"}),
        _make_span("c5_fb", "node:fundamental_brief", "node", attributes={"cycle_id": "c5"}),
    ]
    monkeypatch.setattr(global_trace_store, "_spans", spans_fin_pend)
    g_fin = graph_mod.build_graph_state_for_cycle(cycle_id="c5")
    assert g_fin["status"] == "completed"
